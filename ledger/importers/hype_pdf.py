"""Hype yearly statement (Estratto conto, PDF).

Each movement line starts with the operation date and the booking date
(Data Valuta Addebito), then the signed amount in EUR and the description,
which may continue on the next lines ("TRANSAZIONE ORIGINALE: THB 86,00").
The statement opens and closes with "Saldo contabile al dd/mm/yyyy x,yy":
the movements must add up from one to the other.
"""

import re
from datetime import date, datetime

from .base import (ParsedLine, ParsedStatement, ParseError, add_original_amounts,
                   parse_it_number)
from .pdf import open_pdf

LINE_RE = re.compile(r"^(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\s+(-?[\d.]+,\d{2})\s*(.*)$")
BALANCE_RE = re.compile(r"^Saldo contabile al (\d{2}/\d{2}/\d{4})\s+(-?[\d.]+,\d{2})")
IBAN_RE = re.compile(r"IBAN:?\s*(IT\w{25})", re.IGNORECASE)
# Page furniture between and around the movements.
SKIP = ("Data Data Valuta", "Importo in Euro", "Operazione Addebito", "Pagina ",
        "ESTRATTO CONTO HYPE", "Conto n.", "IBAN", "HYPES.p.A.", "Registro Imprese",
        "02686590023", "Giacenza media")


def _day(text):
    return datetime.strptime(text, "%d/%m/%Y").date()


def parse_pdf(fileobj, password=None):
    with open_pdf(fileobj, password) as pdf:
        pages = [p.extract_text() or "" for p in pdf.pages]
    return parse_text("\n".join(pages))


def parse_text(text):
    st = ParsedStatement(bank="Hype", currency="EUR", opening_balance=None, closing_balance=None)
    if "ESTRATTO CONTO HYPE" not in text:
        raise ParseError("This does not look like a Hype statement.")
    m = IBAN_RE.search(text)
    if m:
        st.account_ref = m.group(1)

    current = None
    started = False
    for raw in text.splitlines():
        line = raw.strip()
        b = BALANCE_RE.match(line)
        if b:
            value = parse_it_number(b.group(2))
            if not started:
                st.opening_balance = value
                st.period_start = date(_day(b.group(1)).year + 1, 1, 1)
                started = True
            else:
                st.closing_balance = value
                st.period_end = _day(b.group(1))
                break
            current = None
            continue
        if not started:
            continue
        m = LINE_RE.match(line)
        if m:
            current = ParsedLine(date=_day(m.group(2)), value_date=_day(m.group(1)),
                                 amount=parse_it_number(m.group(3)), description=m.group(4).strip())
            st.lines.append(current)
        elif current is not None and line and not line.startswith(SKIP):
            current.description = f"{current.description} {line}".strip()
        elif line.startswith(SKIP):
            current = None             # a page break: what follows is a new line or furniture

    if st.opening_balance is None or st.closing_balance is None:
        raise ParseError("The opening or closing balance of the Hype statement was not found.")
    st.lines.sort(key=lambda l: (l.date, l.value_date))
    add_original_amounts(st)
    return st
