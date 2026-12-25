"""Bangkok Bank and KBank statements read directly from the bank's PDF.

Thai banks protect statement PDFs with a password. It is typed in the upload
form, used only to open the file in memory and never stored.

Both statements carry a running balance on every line, so BalanceWalker
decides money in / out from the balance and checks every amount, and the
totals printed by the bank are compared with ours at the end.
"""

import re

from .base import (BalanceWalker, ParsedStatement, ParseError, parse_date, parse_number,
                   parse_time)
from .pdf import open_pdf

AMOUNT = r"-*[\d,]+\.\d{2}"
AMOUNT_RE = re.compile(AMOUNT)


def _lines(pdf):
    for page in pdf.pages:
        yield page, (page.extract_text() or "").splitlines()


def _split_amounts(rest):
    """'TRF. PROMPTPAY 60.00 --21.68 mPhone' ->
    ('TRF. PROMPTPAY', [60.00, -21.68], 'mPhone')"""
    found = list(AMOUNT_RE.finditer(rest))
    if not found:
        return rest.strip(), [], ""
    text = rest[:found[0].start()].strip()
    after = rest[found[-1].end():].strip()
    return text, [parse_number(m.group(0)) for m in found], after


# --------------------------------------------------------------- Bangkok Bank

BBL_LINE = re.compile(r"^(\d{2}/\d{2}/\d{2})\s+(.*)$")
BBL_ACCOUNT = re.compile(r"Account No\.\s*([\d-]+)")
BBL_PERIOD = re.compile(r"Statement Period\s+(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})")
BBL_CURRENCY = re.compile(r"Currency\s+([A-Z]{3})")
BBL_TOTAL_OUT = re.compile(r"Total Debit Amount\s+(" + AMOUNT + ")")
BBL_TOTAL_IN = re.compile(r"Total Credit Amount\s+(" + AMOUNT + ")")


def parse_bbl_pdf(fileobj, password=None):
    with open_pdf(fileobj, password) as pdf:
        first = pdf.pages[0].extract_text() or ""
        if "Bangkok Bank" not in first:
            raise ParseError("This does not look like a Bangkok Bank statement.")
        m = BBL_CURRENCY.search(first)
        st = ParsedStatement(bank="Bangkok Bank", currency=m.group(1) if m else "THB",
                             opening_balance=None, closing_balance=None)
        if m := BBL_ACCOUNT.search(first):
            st.account_ref = m.group(1).replace("-", "")
        if m := BBL_PERIOD.search(first):
            st.period_start, st.period_end = parse_date(m.group(1)), parse_date(m.group(2))

        walker = BalanceWalker(st)
        total_out = total_in = None
        for _page, lines in _lines(pdf):
            for line in lines:
                if m := BBL_TOTAL_OUT.search(line):
                    total_out = parse_number(m.group(1))
                if m := BBL_TOTAL_IN.search(line):
                    total_in = parse_number(m.group(1))
                m = BBL_LINE.match(line)
                if not m:
                    continue
                day = parse_date(m.group(1), "%d/%m/%y")
                text, amounts, via = _split_amounts(m.group(2))
                if not amounts:
                    continue
                if text.upper() == "B/F":
                    walker.opening(day, amounts[-1])
                    continue
                if len(amounts) < 2:
                    raise ParseError(f"Line without amount or balance: {line}")
                walker.movement(day, f"{text} {via}".strip(), amounts[-1], amounts[:-1])
        return walker.finish(total_out=total_out, total_in=total_in)


# ---------------------------------------------------------------------- KBank

KBANK_LINE = re.compile(r"^(\d{2}-\d{2}-\d{2})\s+(?:(\d{2}:\d{2})\s+)?(.*)$")
# The statement comes in English or in Thai (same table, Thai labels):
# เลขที่บัญชีเงินฝาก account number, รอบระหว่างวันที่ period, รวมถอนเงิน / รวมฝากเงิน
# N รายการ total withdrawals / deposits, ยอดยกไป ending balance, ยอดยกมา
# beginning balance, วันที่มีผล the last header line (Eff.Date).
KBANK_ACCOUNT = re.compile(r"(?:Account Number|เลขที่บัญชีเงินฝาก)\s*([\dX]{3}-[\dX]-[\dX]{5}-\d)")   # old ones: XXX-X-XX789-0
KBANK_PERIOD = re.compile(r"(?:Period|รอบระหว่างวันที่)\s+(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})")
KBANK_TOTAL_OUT = re.compile(r"(?:Total Withdrawal|รวมถอนเงิน)\s+\d+\s+(?:Items?|รายการ)\s+(" + AMOUNT + ")")
KBANK_TOTAL_IN = re.compile(r"(?:Total Deposit|รวมฝากเงิน)\s+\d+\s+(?:Items?|รายการ)\s+(" + AMOUNT + ")")
KBANK_ENDING = re.compile(r"(?:Ending Balance|ยอดยกไป)\s+(" + AMOUNT + ")")
KBANK_OPENING_WORDS = {"beginning balance", "ยอดยกมา"}
# The page footer starts with reversed text like ')52-30(' or with these words.
# A description can wrap onto a line with just ")" ("…ประสาท" / ")"): that is
# not the footer, so the reversed text must have digits after the ")".
KBANK_FOOTER = re.compile(r"^\)\d|^FDPBK|FDPBK$|^For more information|^Issued by")
KBANK_HEADER_END = re.compile(r"^(?:Eff\.Date|วันที่มีผล)")


def parse_kbank_pdf(fileobj, password=None):
    with open_pdf(fileobj, password) as pdf:
        first = pdf.pages[0].extract_text() or ""
        if "K PLUS" not in first and "KBank" not in first and "Kasikorn" not in first:
            raise ParseError("This does not look like a KBank statement.")
        st = ParsedStatement(bank="KBank", currency="THB",
                             opening_balance=None, closing_balance=None)
        if m := KBANK_ACCOUNT.search(first):
            st.account_ref = m.group(1).replace("-", "")
        if m := KBANK_PERIOD.search(first):
            st.period_start, st.period_end = parse_date(m.group(1)), parse_date(m.group(2))
        total_out = parse_number(m.group(1)) if (m := KBANK_TOTAL_OUT.search(first)) else None
        total_in = parse_number(m.group(1)) if (m := KBANK_TOTAL_IN.search(first)) else None
        ending = parse_number(m.group(1)) if (m := KBANK_ENDING.search(first)) else None

        walker = BalanceWalker(st)
        for _page, lines in _lines(pdf):
            in_table = False
            for line in lines:
                if not in_table:
                    in_table = bool(KBANK_HEADER_END.match(line))
                    continue
                if KBANK_FOOTER.match(line):
                    break                         # rest of the page is footer
                m = KBANK_LINE.match(line)
                if not m:
                    walker.continuation(line)     # description continues on this line
                    continue
                day = parse_date(m.group(1), "%d-%m-%y")
                text, amounts, details = _split_amounts(m.group(3))
                if not amounts:
                    walker.continuation(line)
                    continue
                if text.lower() in KBANK_OPENING_WORDS:
                    walker.opening(day, amounts[-1])
                    continue
                # The channel (K PLUS, EDC/K SHOP/MYQR…) is part of `details`.
                walker.movement(day, f"{text} {details}".strip(), amounts[-1], amounts[:-1],
                                at=parse_time(m.group(2)))
        return walker.finish(total_out=total_out, total_in=total_in, ending=ending)


# ------------------------------------------------------------------ Krungsri

# 29/12/2025 00:00:00 Interest Deposit 0.01 0.01 Others
# 05/01/2026 10:00:00 Transfer Promp... 100.00 1,500.00 MOBILE KBANK MR. SOMCHAI…
#   To PromptPay ID : X123456                       (continues the line above)
KRUNGSRI_LINE = re.compile(r"^(\d{2}/\d{2}/\d{4})\s+(\d{2}:\d{2}:\d{2})\s+(.*)$")
KRUNGSRI_ACCOUNT = re.compile(r"Account No\.\s*([\d-]+)")
KRUNGSRI_PERIOD = re.compile(r"Period\s+(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})")
KRUNGSRI_TOTAL_OUT = re.compile(r"Total Withdrawal\s+\d+\s+items?\s+(" + AMOUNT + ")", re.I)
KRUNGSRI_TOTAL_IN = re.compile(r"Total Deposit\s+\d+\s+items?\s+(" + AMOUNT + ")", re.I)
KRUNGSRI_SKIP = re.compile(r"^(Page \d+ / \d+|Outstanding|Date/Time|Balance$|Bank of Ayudhya|"
                           r"1222 Rama III|Total (Withdrawal|Deposit))")


def parse_krungsri_pdf(fileobj, password=None):
    """Krungsri (Bank of Ayudhya) e-mail statement. There is no opening line:
    the opening balance is the last balance minus the bank's totals (deposits
    minus withdrawals), then every line is checked against its balance."""
    with open_pdf(fileobj, password) as pdf:
        text = "\n".join(p.extract_text() or "" for p in pdf.pages)
    if "Bank of Ayudhya" not in text and "Krungsri" not in text:
        raise ParseError("This does not look like a Krungsri statement.")
    st = ParsedStatement(bank="Krungsri", currency="THB", opening_balance=None, closing_balance=None)
    if m := KRUNGSRI_ACCOUNT.search(text):
        st.account_ref = m.group(1).replace("-", "")
    if m := KRUNGSRI_PERIOD.search(text):
        st.period_start, st.period_end = parse_date(m.group(1)), parse_date(m.group(2))
    total_out = parse_number(m.group(1)) if (m := KRUNGSRI_TOTAL_OUT.search(text)) else None
    total_in = parse_number(m.group(1)) if (m := KRUNGSRI_TOTAL_IN.search(text)) else None

    rows = []          # [day, text, amount, balance, details, time]
    started = False
    for line in text.splitlines():
        line = line.strip()
        m = KRUNGSRI_LINE.match(line)
        if m:
            started = True
            found = list(AMOUNT_RE.finditer(m.group(3)))
            if len(found) < 2:
                raise ParseError(f"Unreadable Krungsri line: {line}")
            # Amount and balance follow the transaction words; a number in the
            # description after them ("Ref 120.00") is not one of them.
            words = m.group(3)[:found[0].start()].strip()
            details = m.group(3)[found[1].end():].strip()
            rows.append([parse_date(m.group(1)), words, parse_number(found[0].group(0)),
                         parse_number(found[1].group(0)), details, parse_time(m.group(2))])
        elif started and rows and line and not KRUNGSRI_SKIP.match(line):
            rows[-1][4] = f"{rows[-1][4]} {line}".strip()
    walker = BalanceWalker(st)
    if rows:
        if total_in is not None and total_out is not None:
            opening = rows[-1][3] - total_in + total_out
        else:   # no totals: the first line says deposit or withdrawal
            first = rows[0]
            opening = first[3] - first[2] if "deposit" in first[1].lower() else first[3] + first[2]
        walker.opening(rows[0][0], opening)
        for day, words, amount, balance, details, at in rows:
            walker.movement(day, f"{words} {details}".strip(), balance, [amount], at=at)
    else:
        return st                     # no movements: no balance printed either
    return walker.finish(total_out=total_out, total_in=total_in)


# ----------------------------------------------------------------------- SCB

# ยอดเงินคงเหลือยกมา (BALANCE BROUGHT FORWARD) 10,000.00      (top of every page)
# 01/08/26 22:36 X2 ENET 219.00 9,781.00Top-Up WIDx0123/K Plus W
SCB_LINE = re.compile(r"^(\d{2}/\d{2}/\d{2})\s+(\d{2}:\d{2})\s+(\S+)\s+(\S+)\s+(" + AMOUNT + r")\s+("
                      + AMOUNT + r")\s*(.*)$")
SCB_FORWARD = re.compile(r"BALANCE BROUGHT FORWARD\)?\s+(" + AMOUNT + ")")
SCB_ACCOUNT = re.compile(r"(\d{3}-\d{6}-\d)")
SCB_PERIOD = re.compile(r"(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})")
SCB_TOTAL_OUT = re.compile(r"TOTAL AMOUNTS \(Debit\)\s+(" + AMOUNT + ")")
SCB_TOTAL_IN = re.compile(r"TOTAL AMOUNTS \(Credit\)\s+(" + AMOUNT + ")")


def parse_scb_pdf(fileobj, password=None):
    """SCB (Siam Commercial Bank) monthly statement of a savings account.
    Codes: X1 money in, X2 money out; the running balance decides anyway.
    A month without movements has no opening line: it is an empty statement."""
    with open_pdf(fileobj, password) as pdf:
        pages = [p.extract_text() or "" for p in pdf.pages]
    text = "\n".join(pages)
    if "SIAM COMMERCIAL BANK" not in text.upper():
        raise ParseError("This does not look like an SCB statement.")
    st = ParsedStatement(bank="SCB", currency="THB", opening_balance=None, closing_balance=None)
    if m := SCB_ACCOUNT.search(text):
        st.account_ref = m.group(1).replace("-", "")
    if m := SCB_PERIOD.search(text):
        st.period_start, st.period_end = parse_date(m.group(1)), parse_date(m.group(2))
    total_out = parse_number(m.group(1)) if (m := SCB_TOTAL_OUT.search(text)) else None
    total_in = parse_number(m.group(1)) if (m := SCB_TOTAL_IN.search(text)) else None

    walker = BalanceWalker(st)
    for page in pages:
        for line in page.splitlines():
            line = line.strip()
            if m := SCB_FORWARD.search(line):
                walker.opening(st.period_start, parse_number(m.group(1)))
                continue
            m = SCB_LINE.match(line)
            if m:
                day = parse_date(m.group(1), "%d/%m/%y")
                desc = f"{m.group(7).strip()} ({m.group(4)})".strip()
                walker.movement(day, desc, parse_number(m.group(6)), [parse_number(m.group(5))],
                                at=parse_time(m.group(2)))
    if walker.balance is None:
        if not (total_out or total_in):          # a month without movements: no balance printed
            return st
        raise ParseError("The SCB opening balance (BALANCE BROUGHT FORWARD) is missing.")
    return walker.finish(total_out=total_out, total_in=total_in)
