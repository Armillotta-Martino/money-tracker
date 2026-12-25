"""Bank notification emails: who was paid, and when.

Thai statements say only "PMT. PROMPTPAY mPhone" for most payments. The bank
sends an email for each one with the payee and the time; scripts/
read_bank_emails.py turns a Gmail export into a small JSON file of them, and
`apply` matches each to its movement (same account, same day, same amount,
the time when both have one) and fills in what the movement lacks: the
payee and the time of day. Amounts, dates, categories and confirmations are
never changed, and nothing is added: emails with no movement are listed.

One exception, only when ticked on the preview: a period with no statement
between two imported ones (a Gap, e.g. a bank that gives statements for the
last 12 months only). Its emails become movements (unconfirmed, source
"emails"), and one more movement, "Not in the emails", takes the difference
between the statement balances around the gap and what the emails add up to
(money that moved without an email), so the app's balance equals the next
statement again. A statement of that period imported later matches these
movements like hand-typed ones.
"""
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction as db_transaction
from django.utils.translation import gettext as _

from .models import Transaction

FORMAT = "ledger-bank-emails"
MAX_ROWS = 100_000
TIME_SLACK = 5 * 60        # seconds: the email and the statement may differ a little


class BadFile(Exception):
    pass


@dataclass
class Email:
    bank: str
    account: str           # as the email masks it: "006-1-xxx567", "xxx-x-x1234-x"
    day: date
    at: time | None
    amount: Decimal        # negative: money out
    payee: str
    kind: str


@dataclass
class Change:
    """What one email would fill in on its movement."""
    tx: Transaction
    email: Email
    payee: str = ""          # new payee ("" = unchanged)
    at: time | None = None   # new time (None = unchanged)


SOURCE = "emails"                       # Transaction.source of a movement made from an email
SOURCE_DIFFERENCE = "emails:difference"  # ... and of the "Not in the emails" one
# The bank text of a movement made from an email: only words that name nobody
# (suggest._HOW), so suggestions go by the payee, never by this text.
BANK_TEXT = {"payment": "EMAIL PAYMENT", "donation": "EMAIL PAYMENT", "transfer": "EMAIL TRANSFER",
             "top-up": "EMAIL E-WALLET", "atm": "EMAIL CASH WITHDRAWAL ATM"}


def bank_text(email):
    if email.kind in BANK_TEXT:
        return BANK_TEXT[email.kind]
    return "EMAIL DEPOSIT" if email.amount > 0 else "EMAIL WITHDRAWAL"


@dataclass
class Gap:
    """Days with no statement, between two imported ones (importing.coverage
    holes), and the emails of those days that have no movement."""
    account: object
    start: date
    end: date
    emails: list             # [Email], by date
    before: Decimal          # the app's balance at the end of the day before
    after: Decimal | None    # the next statement's opening balance (None: not printed)
    existing: Decimal        # movements the app already has in these days

    @property
    def key(self):
        return f"{self.account.pk}:{self.start.isoformat()}"

    @property
    def day_before(self):
        return self.start - timedelta(days=1)

    @property
    def day_after(self):
        return self.end + timedelta(days=1)

    @property
    def money_in(self):
        return sum((e.amount for e in self.emails if e.amount > 0), Decimal("0"))

    @property
    def money_out(self):
        return sum((e.amount for e in self.emails if e.amount < 0), Decimal("0"))

    @property
    def difference(self):
        """What moved without an email: the "Not in the emails" movement."""
        if self.after is None:
            return None
        return (self.after - self.before - self.existing - self.money_in - self.money_out).quantize(
            self.account.quantum)


@dataclass
class Result:
    changes: list = field(default_factory=list)          # [Change], by date
    matched: int = 0
    payees: int = 0          # movements that got a payee
    times: int = 0           # movements that got the time of day
    unmatched: list = field(default_factory=list)        # [(account, Email)], not in a gap
    other_accounts: Counter = field(default_factory=Counter)  # masked account -> emails
    gaps: list = field(default_factory=list)             # [Gap]
    added: list = field(default_factory=list)            # [(Gap, emails added, difference)] when saved


def read_file(upload):
    """The emails of an uploaded read_bank_emails.py file."""
    try:
        data = json.loads(upload.read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise BadFile(_("This is not a bank emails file (make it with scripts/read_bank_emails.py)."))
    if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("movements"), list):
        raise BadFile(_("This is not a bank emails file (make it with scripts/read_bank_emails.py)."))
    rows = []
    for raw in data["movements"][:MAX_ROWS]:
        try:
            rows.append(Email(
                bank=str(raw["bank"])[:10], account=str(raw["account"])[:40],
                day=date.fromisoformat(raw["date"]),
                at=time.fromisoformat(raw["time"]) if raw.get("time") else None,
                amount=Decimal(str(raw["amount"])), payee=str(raw.get("payee") or "").strip()[:200],
                kind=str(raw.get("kind") or "")[:30]))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
    return rows


def _pattern(masked):
    """'006-1-xxx567' -> a regex for the account number: x = any digit."""
    chars = re.sub(r"[^\dxX]", "", masked)
    if len(chars) < 6 or not re.search(r"\d{3}", chars):
        return None
    return re.compile("".join(r"\d" if c in "xX" else c for c in chars))


def account_for(accounts, masked):
    """The account whose number fits the masked one, if exactly one does."""
    pattern = _pattern(masked)
    if pattern is None:
        return None
    fits = [a for a in accounts if any(pattern.fullmatch(r) for r in a.refs() if r.isdigit())]
    return fits[0] if len(fits) == 1 else None


def _seconds(t):
    return t.hour * 3600 + t.minute * 60 + t.second


def apply(accounts, emails, save=True, skip=(), fill=(), user=None):
    """Fill in payee and time of the movements of `accounts` that the
    `emails` are about. Returns a Result. `save=False`: only the preview
    (result.changes, result.gaps), nothing written. `skip`: ids of movements
    to leave as they are (unticked on the preview). `fill`: keys of the gaps
    whose emails become movements, made by `user` (ticked on the preview)."""
    from . import transfers
    result = Result()
    by_account = defaultdict(list)
    for e in emails:
        account = account_for(accounts, e.account)
        if account is None:
            result.other_accounts[e.account] += 1
        else:
            by_account[account].append(e)
    changed = {}
    for account, rows in by_account.items():
        lost = []
        # An alert ("Withdraw/Transfer/Payment Notification") repeats a
        # confirmation that names the payee: only the confirmation counts.
        named = {(e.day, e.amount) for e in rows if e.payee}
        rows = [e for e in rows if e.payee or (e.day, e.amount) not in named or e.amount > 0]
        pool = defaultdict(list)
        for tx in (Transaction.objects.filter(account=account,
                                              date__range=(min(e.day for e in rows), max(e.day for e in rows)))
                   .select_related("account").order_by("date", "time", "pk")):
            pool[(tx.date, tx.amount)].append(tx)
        for e in sorted(rows, key=lambda e: (e.day, e.at or time())):
            cands = pool.get((e.day, e.amount), [])
            if e.at:
                close = [t for t in cands if t.time and abs(_seconds(t.time) - _seconds(e.at)) <= TIME_SLACK]
                cands = close or [t for t in cands if not t.time]
            if not cands:
                lost.append(e)
                continue
            tx = cands[0]
            pool[(e.day, e.amount)].remove(tx)
            result.matched += 1
            change = Change(tx=tx, email=e,
                            payee=e.payee if e.payee and not tx.payee else "",
                            at=e.at.replace(microsecond=0) if e.at and not tx.time else None)
            if not (change.payee or change.at):
                continue
            result.changes.append(change)
            if tx.pk in skip:
                continue
            result.payees += bool(change.payee)
            result.times += bool(change.at)
            if not save:
                continue                  # the preview shows the movement as it is now
            if change.payee:
                tx.payee = change.payee
            if change.at:
                tx.time = change.at
            changed[tx.pk] = tx
        gaps, rest = _gaps(account, lost)
        result.gaps.extend(gaps)
        result.unmatched.extend((account, e) for e in rest)
    result.changes.sort(key=lambda c: (c.tx.account.name, c.tx.date, c.tx.pk))
    result.gaps.sort(key=lambda g: (g.account.name, g.start))
    if changed and save:
        Transaction.objects.bulk_update(list(changed.values()), ["payee", "time"], batch_size=500)
    if save:
        for gap in result.gaps:
            if gap.key in fill:
                result.added.append((gap, *_add(gap, user)))
    if save and (changed or result.added):
        transfers.movements_changed()
    result.unmatched.sort(key=lambda r: (r[0].name, r[1].day))
    return result


def _gaps(account, emails):
    """The Gaps of `account` that some of `emails` (emails with no movement)
    fall in, and the emails outside every gap."""
    from django.db.models import Sum
    from . import importing
    from .models import Account
    gaps, rest = [], list(emails)
    if not rest:
        return gaps, rest
    cov = importing.coverage(Account.objects.filter(pk=account.pk))[0]
    for (start, end), after in zip(cov.holes, cov.hole_openings):
        inside = [e for e in rest if start <= e.day <= end]
        if not inside:
            continue
        rest = [e for e in rest if not start <= e.day <= end]
        existing = (account.transactions.filter(date__range=(start, end))
                    .aggregate(s=Sum("amount"))["s"] or 0)
        gaps.append(Gap(account=account, start=start, end=end,
                        emails=sorted(inside, key=lambda e: (e.day, e.at or time())),
                        before=account.balance(start - timedelta(days=1)), after=after,
                        # SQLite sums decimals as floats: back to cents.
                        existing=Decimal(str(existing)).quantize(account.quantum)))
    return gaps, rest


@db_transaction.atomic
def _add(gap, user):
    """The movements of a gap's emails, and "Not in the emails" for the
    difference to the next statement. Returns (emails added, the difference
    added or None)."""
    from . import cash
    account, n = gap.account, 0
    for e in gap.emails:
        text = bank_text(e)
        tx = Transaction.objects.create(
            account=account, date=e.day, time=e.at.replace(microsecond=0) if e.at else None,
            amount=e.amount, original_amount=e.amount, original_currency=account.currency,
            description=text, bank_description=text, payee=e.payee, created_by=user, source=SOURCE)
        n += 1
        cash.move(user, tx)          # an ATM withdrawal goes into the cash wallet, as on import
    diff = gap.difference
    if diff:
        Transaction.objects.create(
            account=account, date=gap.end, amount=diff, original_amount=diff,
            original_currency=account.currency, description="Not in the emails",
            note=(f"No statement from {gap.start:%d/%m/%Y} to {gap.end:%d/%m/%Y}. The balance was "
                  f"{gap.before} at the end of {gap.day_before:%d/%m/%Y} and {gap.after} "
                  f"at the start of {gap.day_after:%d/%m/%Y} (statement); the "
                  f"{len(gap.emails)} emails of these days add up to {gap.money_in + gap.money_out}. "
                  "This is the rest: money that came in or went out without an email."),
            created_by=user, source=SOURCE_DIFFERENCE)
    return n, diff or None
