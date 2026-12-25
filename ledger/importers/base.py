"""What every statement parser returns (ParsedStatement with ParsedLine rows),
its errors, and helpers shared by the parsers: Italian / Thai numbers and
dates, BalanceWalker (each line must lead to the printed balance) and the
original amounts of payments in another currency.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as _time
from decimal import Decimal


class ParseError(Exception):
    """The file is not in the expected format."""


class PasswordRequired(ParseError):
    """The PDF is protected and the password is missing or wrong."""


@dataclass
class ParsedLine:
    date: date                 # booking date (data operazione)
    amount: Decimal            # signed, in the statement currency: negative = money out
    description: str
    value_date: date | None = None
    time: _time | None = None  # time of day, when the statement prints it
    # Original amount when the bank shows it, e.g. "Transazione originale: THB 1515,00".
    original_amount: Decimal | None = None
    original_currency: str | None = None


@dataclass
class ParsedStatement:
    bank: str
    currency: str
    opening_balance: Decimal | None
    closing_balance: Decimal | None
    period_start: date | None = None
    period_end: date | None = None
    account_ref: str = ""      # IBAN or account number, to check the right account was picked
    lines: list[ParsedLine] = field(default_factory=list)
    # Things the user should know, e.g. "2 pending movements were skipped".
    notes: list[str] = field(default_factory=list)

    @property
    def total(self):
        return sum((l.amount for l in self.lines), Decimal("0"))

    def check_balances(self):
        """Opening balance + movements must equal the closing balance.

        Returns the difference (0 when the statement is consistent), or None
        when the statement has no balances to check."""
        if self.opening_balance is None or self.closing_balance is None:
            return None
        return self.opening_balance + self.total - self.closing_balance


def parse_it_number(text):
    """'+13.090,30' -> Decimal('13090.30'); '1,75' -> Decimal('1.75')."""
    t = text.strip().replace(".", "").replace(",", ".")
    return Decimal(t)


NUMBER_IN_TEXT = re.compile(r"[-+]?\d[\d.,]*")


def parse_number(value):
    """Read an amount whatever its style: 17086.32, '12,203.32   mPhone',
    '8.063,48', '157'. Returns None when there is no number.

    The separator followed by exactly two digits at the end is the decimal
    point; every other dot or comma is a thousands separator."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    m = NUMBER_IN_TEXT.search(str(value))
    if not m:
        return None
    text = m.group(0).rstrip(".,")
    sign = "-" if text.startswith("-") else ""
    text = text.lstrip("+-")
    if re.search(r"[.,]\d{2}$", text):
        whole, cents = text[:-3], text[-2:]
    else:
        whole, cents = text, "00"
    whole = re.sub(r"[.,]", "", whole) or "0"
    return Decimal(f"{sign}{whole}.{cents}")


def parse_date(value, fmt="%d/%m/%Y"):
    """A date from a real Excel date or from text in `fmt` (day first by default)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            return None
    return None


class BalanceWalker:
    """Builds a statement from lines that carry a running balance (Thai banks).

    The balance is the most reliable information: each movement is the change
    in balance, and the amount printed on the line must be equal to it.
    """

    MAX_DAYS_BACK = 7   # banks sometimes book a debit a few days in the past

    def __init__(self, statement):
        self.st = statement
        self.balance = None
        self.current = None
        self.last_date = None

    def opening(self, day, value):
        """'B/F' / 'Beginning Balance' row; repeated on every page by some banks."""
        if self.balance is None:
            self.st.opening_balance = self.balance = value
        elif value != self.balance:
            raise ParseError(f"Page opening balance {value} does not continue from "
                             f"{self.balance} ({day}).")
        self.current = None

    def movement(self, day, description, balance, stated, at=None):
        if self.balance is None:
            raise ParseError("The opening balance row (B/F / Beginning Balance) is missing.")
        if self.last_date and (self.last_date - day).days > self.MAX_DAYS_BACK:
            raise ParseError(f"Dates go backwards ({self.last_date} then {day}): day and "
                             "month may have been swapped.")
        self.last_date = max(self.last_date or day, day)
        change = balance - self.balance
        if change == 0:
            self.current = None        # e.g. 'Open Account': no money moves
            return
        stated = [a for a in stated if a]
        if stated and abs(change) not in stated:
            raise ParseError(f"On {day} '{description}' the balance changes by {change} "
                             f"but the amount is {stated[0]}.")
        self.current = ParsedLine(date=day, amount=change, description=description.strip(),
                                  time=at)
        self.st.lines.append(self.current)
        self.balance = balance

    def continuation(self, text):
        if self.current is not None and text:
            self.current.description = f"{self.current.description} {text.strip()}".strip()

    def finish(self, *, total_out=None, total_in=None, ending=None):
        """Close the statement and compare with the totals printed by the bank."""
        if self.balance is None:
            raise ParseError(f"This does not look like a {self.st.bank} statement.")
        self.st.closing_balance = self.balance
        ours_out = -sum((l.amount for l in self.st.lines if l.amount < 0), Decimal("0"))
        ours_in = sum((l.amount for l in self.st.lines if l.amount > 0), Decimal("0"))
        for label, theirs, ours in (("money out", total_out, ours_out),
                                    ("money in", total_in, ours_in),
                                    ("ending balance", ending, self.balance)):
            if theirs is not None and theirs != ours:
                raise ParseError(f"The bank's total {label} is {theirs}, the file gives "
                                 f"{ours}: some lines were not read correctly.")
        if self.st.lines:
            self.st.period_start = self.st.period_start or self.st.lines[0].date
            self.st.period_end = self.st.period_end or self.st.lines[-1].date
        return self.st


TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*$")


def parse_time(value):
    """"16:16", "16:16:26" or a time / datetime cell -> time; None when it is
    not a time (e.g. KBank's column also holds effective dates). 00:00:00 is
    what Krungsri prints for interest and fees: no real time, so None."""
    if isinstance(value, datetime):
        value = value.time()
    if isinstance(value, _time):
        found = value.replace(microsecond=0)
    else:
        m = TIME_RE.match(str(value or ""))
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            return None
        found = _time(int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
    return None if found == _time(0, 0) else found


ORIGINAL_RE = re.compile(
    r"Transazione originale:\s*([A-Z]{3})\s*([\d.]+,\d{2})", re.IGNORECASE)


def add_original_amounts(statement):
    """Fill the original currency when the bank writes it in the description
    (Fineco and Hype: 'Transazione originale: THB 1515,00')."""
    for line in statement.lines:
        m = ORIGINAL_RE.search(line.description)
        if m:
            line.original_currency = m.group(1).upper()
            orig = parse_it_number(m.group(2))
            line.original_amount = -orig if line.amount < 0 else orig
