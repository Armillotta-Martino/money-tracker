"""Fineco quarterly statement (Estratto conto, PDF).

The movements table has the columns DATA OPERAZIONE, DATA VALUTA, USCITE,
ENTRATE, DESCRIZIONE OPERAZIONE. Each line has ONE unsigned amount: whether it
is money out or money in depends only on the column it is printed in, so the
parser reads word positions (pdfplumber) instead of plain text:
an amount that ends before the ENTRATE header starts is in USCITE.

Long descriptions continue on the next line(s) without dates.
"""

import re
from datetime import date, datetime

from .base import (ParsedLine, ParsedStatement, ParseError, add_original_amounts,
                   parse_it_number)
from .pdf import open_pdf

DATE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{2}$")
NUM_RE = re.compile(r"^[+-]?\d{1,3}(\.\d{3})*,\d{2}$")
DOC_DATE_RE = re.compile(r"Data Documento\s+(\d{2}\.\d{2}\.\d{4})")
IBAN_RE = re.compile(r"IT\d{2}\s?[A-Z](\s?\d){10,}[\d ]+")

MONTHS = {m: i for i, m in enumerate(
    ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
     "agosto", "settembre", "ottobre", "novembre", "dicembre"], start=1)}
PERIOD_RE = re.compile(r"Estratto conto ((?:[A-Za-z]+(?: - )?)+) (\d{4})")

LINE_TOLERANCE = 2.5   # points: words within this vertical distance are on one line


def _d(text):
    return datetime.strptime(text, "%d.%m.%y").date()


def _group_lines(words):
    """Group words into text lines by their vertical position."""
    lines = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= LINE_TOLERANCE:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(l, key=lambda w: w["x0"]) for l in lines]


def _header(words):
    """Positions of the movements table columns on this page, or None."""
    by_text = {}
    for w in words:
        by_text.setdefault(w["text"], []).append(w)
    if "USCITE" not in by_text or "ENTRATE" not in by_text:
        return None
    entrate = by_text["ENTRATE"][0]
    descr = next((w for w in by_text.get("DESCRIZIONE", [])
                  if abs(w["top"] - entrate["top"]) < LINE_TOLERANCE), None)
    if descr is None:
        return None
    return {"top": entrate["top"], "entrate_x0": entrate["x0"], "descr_x0": descr["x0"]}


def parse_pdf(fileobj, password=None):
    statement = ParsedStatement(bank="Fineco", currency="EUR",
                                opening_balance=None, closing_balance=None)
    with open_pdf(fileobj, password) as pdf:
        first_text = pdf.pages[0].extract_text() or ""
        if "Fineco" not in first_text and "FEBIITM" not in first_text:
            raise ParseError("This does not look like a Fineco statement.")

        m = DOC_DATE_RE.search(first_text)
        if m:
            statement.period_end = datetime.strptime(m.group(1), "%d.%m.%Y").date()
        m = PERIOD_RE.search(first_text)
        if m:
            first_month = m.group(1).split(" - ")[0].strip().lower()
            if first_month in MONTHS:
                statement.period_start = date(int(m.group(2)), MONTHS[first_month], 1)
        m = IBAN_RE.search(first_text)
        if m:
            statement.account_ref = m.group(0).replace(" ", "").strip()

        current = None
        finished = False
        for page in pdf.pages:
            if finished:
                break
            words = page.extract_words()
            head = _header(words)
            if head is None:
                continue
            for line in _group_lines([w for w in words if w["top"] > head["top"] + 1]):
                texts = [w["text"] for w in line]
                joined = " ".join(texts)
                if joined.startswith("segue a pagina"):
                    break                                    # rest of the page is footer
                if "Saldo iniziale" in joined:
                    # The first statement after opening the account has no number: 0.
                    statement.opening_balance = (parse_it_number(texts[0])
                                                 if NUM_RE.match(texts[0]) else 0)
                    continue
                if "Saldo finale" in joined and NUM_RE.match(texts[0]):
                    statement.closing_balance = parse_it_number(texts[0])
                    finished = True
                    break
                if len(texts) >= 3 and DATE_RE.match(texts[0]) and DATE_RE.match(texts[1]):
                    amount_word = next((w for w in line[2:] if NUM_RE.match(w["text"])), None)
                    if amount_word is None:
                        raise ParseError(f"No amount on line: {joined}")
                    value = parse_it_number(amount_word["text"])
                    is_out = amount_word["x1"] <= head["entrate_x0"]
                    descr = " ".join(w["text"] for w in line
                                     if w["x0"] >= head["descr_x0"] - 1)
                    current = ParsedLine(date=_d(texts[0]), value_date=_d(texts[1]),
                                         amount=-value if is_out else value,
                                         description=descr)
                    statement.lines.append(current)
                elif current is not None and line[0]["x0"] >= head["descr_x0"] - 1:
                    current.description += " " + joined         # continuation line
            # A new page starts a new table: continuation lines never cross pages.
            current = None

    if statement.opening_balance is None or statement.closing_balance is None:
        raise ParseError("Could not find the opening/closing balance (Saldo iniziale/finale).")

    add_original_amounts(statement)
    return statement
