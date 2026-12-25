"""Import the Google Sheets history (2018 onwards) and check it against the Recap.

Used by `manage.py import_sheets`. Rules:
- Each row becomes a transaction in the account named in the "Account" column
  (created for the owner if missing). Out = negative.
- Category = Primary › Secondary of the row (created if missing).
- Description = "Expense name – Detail"; the bank text goes to the bank
  description, "Date Execution" to the value date.
- Running it again adds only rows that are not there yet (`Transaction.source`).
- If the account already has the same movement (same amount, within 3 days),
  for example from a statement imported before, the row is joined to it
  instead of creating a second one; an empty category or description is filled.
- A bank statement imported later matches these rows like entries typed by
  hand, so nothing is counted twice.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction as db

from . import reports
from .importers import sheets
from .models import Account, Category, Transaction

MATCH_DAYS = 3

# Sheet account name (lower case) -> (name in the app, kind, currency)
ACCOUNTS = {
    "fineco": ("Fineco", Account.BANK, "EUR"),
    "hype": ("Hype", Account.BANK, "EUR"),
    "bangkok bank": ("Bangkok Bank", Account.BANK, "THB"),
    "kbank": ("KBank", Account.BANK, "THB"),
    "krungsri": ("Krungsri", Account.BANK, "THB"),
    "trade republic": ("Trade Republic", Account.BANK, "EUR"),
    "eth": ("ETH", Account.CRYPTO, "ETH"),
}


@dataclass
class Result:
    rows: int = 0
    created: int = 0
    joined: int = 0            # joined to a movement already in the app
    skipped: int = 0           # already imported by an earlier run
    accounts_created: list = field(default_factory=list)
    openings_changed: list = field(default_factory=list)
    categories_created: list = field(default_factory=list)
    problems: list = field(default_factory=list)


def _description(row):
    if row.name and row.detail:
        return f"{row.name} – {row.detail}"[:255]
    return (row.name or row.detail)[:255]


def _source_keys(rows):
    """A stable key per row: account, date and amount, plus a counter for
    identical movements on the same day. Independent of the Excel row number."""
    seen = Counter()
    keys = []
    for r in rows:
        base = f"sheets:{r.account.lower()}:{r.date.isoformat()}:{r.amount}"
        seen[base] += 1
        keys.append(f"{base}:{seen[base]}")
    return keys


class _Categories:
    def __init__(self, result):
        self.result = result
        self.cache = {}

    def get(self, primary, secondary):
        if not primary:
            return None
        key = (primary.lower(), secondary.lower())
        if key in self.cache:
            return self.cache[key]
        if key == ("banks", "movement"):
            # The Sheets' "Movement" is the app's one transfer category.
            from .transfers import transfer_category
            self.cache[key] = transfer_category()
            return self.cache[key]
        parent = Category.objects.filter(parent=None, name_en__iexact=primary).first()
        if parent is None:
            parent = Category.objects.create(name_en=primary)
            self.result.categories_created.append(primary)
        cat = parent
        if secondary:
            cat = Category.objects.filter(parent=parent, name_en__iexact=secondary).first()
            if cat is None:
                cat = Category.objects.create(
                    parent=parent, name_en=secondary,
                    counts_as_spending=parent.counts_as_spending)
                self.result.categories_created.append(f"{primary} › {secondary}")
        self.cache[key] = cat
        return cat


def _account_for(name, rows, owner, result):
    app_name, kind, currency = ACCOUNTS.get(
        name.lower(), (name, Account.BANK, rows[0].currency or "EUR"))
    first = min(r.date for r in rows)
    acc = Account.objects.filter(owner=owner, name__iexact=app_name).first()
    if acc is None:
        acc = Account.objects.create(
            name=app_name, kind=kind, currency=currency, owner=owner,
            visibility=Account.PERSONAL, opening_balance=Decimal("0"), opening_date=first,
            # Crypto and other non-bank holdings are valued in the investments step.
            is_active=kind != Account.CRYPTO)
        result.accounts_created.append(app_name)
    elif acc.opening_date > first:
        # The history starts earlier than the account in the app: the Sheets
        # balances start from zero, so the opening balance moves to the start.
        result.openings_changed.append(
            f"{acc.name}: opening {acc.opening_balance} on {acc.opening_date} "
            f"→ 0 on {first}")
        acc.opening_balance = Decimal("0")
        acc.opening_date = first
        acc.save(update_fields=["opening_balance", "opening_date"])
    return acc


@db.atomic
def import_rows(rows, owner):
    """Import SheetRows for `owner`. Returns a Result."""
    result = Result(rows=len(rows))
    rows = sorted(rows, key=lambda r: (r.account.lower(), r.date, r.year, r.month, r.row))
    keys = _source_keys(rows)
    categories = _Categories(result)

    by_account = defaultdict(list)
    for row, key in zip(rows, keys):
        by_account[row.account].append((row, key))

    for name, items in by_account.items():
        account = _account_for(name, [r for r, _ in items], owner, result)
        done = set(Transaction.objects.filter(account=account, source__startswith="sheets:")
                   .values_list("source", flat=True))
        # Movements already in the app that a row may join (e.g. from a statement).
        existing = defaultdict(list)
        for tx in Transaction.objects.filter(account=account, source="").select_related("category"):
            existing[tx.amount].append(tx)
        taken = set()
        new = []
        for row, key in items:
            if key in done:
                result.skipped += 1
                continue
            if row.currency and row.currency != account.currency:
                result.problems.append(
                    f"{row.where}: currency {row.currency} is not the {account.name} "
                    f"currency ({account.currency}); skipped")
                continue
            category = categories.get(row.primary, row.secondary)
            match = None
            for tx in existing.get(row.amount, []):
                if tx.pk in taken or abs((tx.date - row.date).days) > MATCH_DAYS:
                    continue
                if match is None or abs((tx.date - row.date).days) < abs((match.date - row.date).days):
                    match = tx
            if match is not None:
                taken.add(match.pk)
                match.source = key
                if match.category_id is None:
                    match.category = category
                if not match.description:
                    match.description = _description(row)
                if not match.bank_description:
                    match.bank_description = row.bank_description[:500]
                match.save(update_fields=["source", "category", "description",
                                          "bank_description"])
                result.joined += 1
                continue
            new.append(Transaction(
                account=account, date=row.date, value_date=row.value_date,
                amount=row.amount, original_amount=row.amount,
                original_currency=account.currency,
                description=_description(row), bank_description=row.bank_description[:500],
                category=category, created_by=owner, source=key))
        Transaction.objects.bulk_create(new, batch_size=500)
        result.created += len(new)
    return result


def read_folder(folder):
    """All rows and Recaps of a folder with the "YYYY - Inputs*.xlsx" files."""
    rows, problems, recaps = [], [], {}
    for year, (inputs, recap) in sheets.find_files(folder).items():
        r, p = sheets.read_inputs(inputs)
        rows += r
        problems += p
        if recap is not None:
            recaps[year] = sheets.read_recap(recap)
    return rows, problems, recaps


# ---------------------------------------------------------------- parity

@dataclass
class Difference:
    year: int
    month: int
    what: str
    sheet: Decimal
    app: Decimal

    def __str__(self):
        return (f"{self.year}-{self.month:02d} {self.what}: Sheets {self.sheet} · "
                f"app {self.app} · diff {self.app - self.sheet}")


def check(owner, recaps, account_names=None, tolerance=Decimal("0.01")):
    """Compare the app with each Recap: every primary category per month (EUR)
    and every account balance at each month end. Returns [Difference]."""
    diffs = []
    accounts = {}
    for name in account_names or []:
        app_name = ACCOUNTS.get(name.lower(), (name,))[0]
        acc = Account.objects.filter(owner=owner, name__iexact=app_name).first()
        if acc:
            accounts[name] = acc
    in_report = Account.objects.filter(pk__in=[a.pk for a in accounts.values()])
    for year, recap in sorted(recaps.items()):
        rep = reports.year_by_category(owner, year, "EUR", accounts=in_report)
        for primary, values in recap.categories.items():
            line = rep.line_for(primary)
            for m in range(12):
                app = line.months[m] if line else Decimal("0")
                if abs(app - values[m]) > tolerance:
                    diffs.append(Difference(year, m + 1, primary, values[m], app))
        for name, values in recap.balances.items():
            acc = accounts.get(name)
            if acc is None:
                continue
            for m in range(12):
                if values[m] is None:
                    continue
                month_end = (date(year, 12, 31) if m == 11
                             else date(year, m + 2, 1) - timedelta(days=1))
                app = acc.balance(month_end)
                if abs(app - values[m]) > tolerance:
                    diffs.append(Difference(year, m + 1, f"balance {name}", values[m], app))
    return diffs
