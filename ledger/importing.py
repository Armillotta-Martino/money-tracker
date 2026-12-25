"""Bank statement import: preview, matching, reconciliation, confirmation.

Flow:
  1. create_preview()  parses the file and classifies every line:
       duplicate – the same statement line is already in the app,
       match     – an entry added by hand on the phone (same account, amount,
                   date within MATCH_DAYS); confirming replaces its estimate
                   with the real bank amount,
       new       – everything else, with a suggested category.
  2. The user reviews the preview page.
  3. confirm()  writes the transactions in one database transaction.

Nothing is written to the ledger until confirm().
"""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from django.db import transaction as db_transaction
from django.utils import timezone

from . import cash
from .importers import AUTO, PARSERS, ParseError, PasswordRequired, detect_format
from .models import Account, ImportBatch, ImportLine, Rule, Transaction

MATCH_DAYS = 3
# An estimated amount (foreign currency at market rate) may differ from the
# bank's real amount by the card's exchange fee.
ESTIMATE_TOLERANCE = Decimal("0.05")


class ImportRejected(Exception):
    """The statement cannot be imported; the message says why."""


class NeedsPassword(ImportRejected):
    """The PDF is protected: ask for (or correct) the password."""


class NeedsAccount(ImportRejected):
    """The account could not be found from the statement: ask which one."""


def merchant_key(text):
    """Short, stable key for a bank description, used to learn categories.

    'Remitly Cork Ie Carta N. ***** 111 Data Operazione 06/03/25' -> 'remitly cork ie'
    """
    text = re.split(r"\s+Carta N", text, maxsplit=1)[0]
    text = re.sub(r"[\d*./:-]+", " ", text.lower())
    return " ".join(text.split()[:4])


def short_description(text):
    """Bank text without the card number / dates tail, for the transaction list."""
    return re.split(r"\s+Carta N", text, maxsplit=1)[0][:255]


def fingerprints(lines):
    """One id per statement line: date, amount, description and, for identical
    lines on the same day (two coffees of 1,50), their order."""
    seen = Counter()
    result = []
    for l in lines:
        base = f"{l.date.isoformat()}|{l.amount}|{' '.join(l.description.lower().split())}"
        seen[base] += 1
        result.append(f"{base}|{seen[base]}"[:200])
    return result


def fill_times(account, statement):
    """Movements of `account` already imported from these statement lines
    (same fingerprint) but without the time of day get the time the
    statement prints: statements imported before times were kept can be
    uploaded again to add them. Nothing else changes. Returns how many."""
    n = 0
    for line, fp in zip(statement.lines, fingerprints(statement.lines)):
        if line.time:
            n += Transaction.objects.filter(account=account, fingerprint=fp,
                                            time__isnull=True).update(time=line.time)
    return n


# Statements that print the time of each movement.
TIMED_PARSERS = {"kbank_pdf", "krungsri_pdf", "scb_pdf", "kbank_xlsx"}


def missing_times(batch):
    """How many movements of this statement's lines have no time yet, when
    the statement prints times (0 otherwise): the import page then offers
    to add them."""
    if batch.parser not in TIMED_PARSERS or batch.status != ImportBatch.CONFIRMED:
        return 0
    fps = batch.lines.values_list("fingerprint", flat=True)
    return Transaction.objects.filter(account=batch.account, fingerprint__in=fps,
                                      time__isnull=True).count()


def add_times(batch, password=None):
    """Read the stored statement file again and give its movements the time
    of day they lack (fill_times). `password` opens a locked PDF in memory,
    never stored. Raises NeedsPassword / ImportRejected. Returns how many."""
    try:
        with batch.file.open("rb") as fh:
            statement = PARSERS[batch.parser](fh, password=password)
    except PasswordRequired as e:
        raise NeedsPassword(str(e)) from None
    except (ParseError, OSError, ValueError) as e:
        raise ImportRejected(str(e)) from e
    return fill_times(batch.account, statement)


class CategorySuggester:
    """Suggests a category for a bank description: first the user's rules,
    then the category used last time for the same merchant on this account.
    Rules and history are loaded once per import."""

    def __init__(self, account, user=None):
        self.account, self.user = account, user
        self.rules = list((Rule.objects.filter(account__isnull=True)
                           | Rule.objects.filter(account=account))
                          .select_related("category").order_by("priority", "id"))
        self.history = {}               # merchant key -> {category ids seen}
        for desc, cat_id in (Transaction.objects
                             .filter(account=account, category__isnull=False)
                             .exclude(bank_description="")
                             .order_by("-date", "-id")
                             .values_list("bank_description", "category_id")[:5000]):
            self.learn(desc, cat_id)

    def learn(self, description, category_id):
        self.history.setdefault(merchant_key(description), set()).add(category_id)

    def _from_history(self, description):
        """The category of the same merchant (first 4 words) on this account,
        only when that merchant always had the same one and the words name
        a shop, not a way of paying."""
        from . import suggest
        key = merchant_key(description)
        cats = self.history.get(key, ())
        if len(cats) != 1 or not suggest.names_payee(key):
            return None
        return next(iter(cats))

    def suggest(self, description):
        return self.suggest_both(description)[0]

    def suggest_both(self, description):
        """(category id, description): the user's rules first, then the same
        bank text seen before (category and the description given then, on
        this account, else on any account the user can see), then the
        category used last time for the same merchant on this account."""
        from . import suggest
        text = description.lower()
        rule = next((r.category_id for r in self.rules if r.pattern.lower() in text), None)
        cat_id, desc = suggest.from_bank_text([self.account], description)
        if not (cat_id or desc) and self.user is not None:
            cat_id, desc = suggest.from_bank_text(
                Account.objects.visible_to(self.user).exclude(pk=self.account.pk), description)
        return rule or cat_id or self._from_history(description), desc


def _find_manual_match(account, line, taken):
    candidates = (Transaction.objects
                  .filter(account=account, import_batch__isnull=True, fingerprint="",
                          date__gte=line.date - timedelta(days=MATCH_DAYS),
                          date__lte=line.date + timedelta(days=MATCH_DAYS))
                  .exclude(pk__in=taken))
    best = None
    for tx in candidates:
        if (tx.amount < 0) != (line.amount < 0):
            continue
        if tx.amount_is_estimated:
            ok = abs(tx.amount - line.amount) <= abs(line.amount) * ESTIMATE_TOLERANCE
        else:
            ok = tx.amount == line.amount
        if ok and (best is None or abs(tx.date - line.date) < abs(best.date - line.date)):
            best = tx
    return best


def normalize_ref(ref):
    """'123-4-56789-0' / 'IT60 X054…' -> '1234567890' / 'IT60X054…'"""
    return "".join(ch for ch in (ref or "").upper() if ch.isalnum())


def create_preview(*, user, uploaded_file, account=None, parser=AUTO, password=None):
    """Parse a statement and build the preview.

    `parser` may be AUTO (recognised from the content) and `account` may be
    None (found from the IBAN / account number printed on the statement).
    `password` opens protected PDFs; it is used in memory only, never stored."""
    content = uploaded_file.read()
    sha = hashlib.sha256(content).hexdigest()
    uploaded_file.seek(0)

    try:
        if parser == AUTO:
            parser = detect_format(uploaded_file, password)
        if parser not in PARSERS:
            raise ImportRejected("Unknown statement format.")
        uploaded_file.seek(0)
        statement = PARSERS[parser](uploaded_file, password=password)
    except PasswordRequired as e:
        raise NeedsPassword(str(e)) from None
    except ParseError as e:
        raise ImportRejected(str(e)) from e

    ref = normalize_ref(statement.account_ref)
    if account is None:
        candidates = [a for a in accounts_for_import(user)
                      if ref and a.matches_ref(ref)]
        if len(candidates) != 1:
            raise NeedsAccount(
                f"Choose the account for this {statement.bank} statement"
                + (f" (number {statement.account_ref})." if ref else "."))
        account = candidates[0]

    if statement.currency != account.currency:
        raise ImportRejected(f"The statement is in {statement.currency}, "
                             f"the account in {account.currency}.")
    if account.refs() and ref and not account.matches_ref(ref):
        raise ImportRejected(f"This statement is for account {statement.account_ref}, "
                             f"not {account.bank_ref}.")
    diff = statement.check_balances()
    if diff:
        raise ImportRejected(
            f"The statement does not add up: opening balance + movements differs from "
            f"the closing balance by {diff}. The file may be incomplete or misread.")

    existing = set(Transaction.objects.filter(account=account)
                   .exclude(fingerprint="").values_list("fingerprint", flat=True))
    timed = fill_times(account, statement)
    # The same file again is refused only when every line of it is in the app:
    # a file imported a few lines at a time can come back for the rest.
    if (ImportBatch.objects.filter(account=account, file_sha256=sha,
                                   status=ImportBatch.CONFIRMED).exists()
            and set(fingerprints(statement.lines)) <= existing):
        raise ImportRejected("This file has already been imported into this account."
                             + (f" The time of day was added to {timed} of its movements."
                                if timed else ""))

    uploaded_file.seek(0)
    with db_transaction.atomic():
        batch = ImportBatch.objects.create(
            account=account, parser=parser, file=uploaded_file,
            filename=getattr(uploaded_file, "name", "statement")[:255], file_sha256=sha,
            period_start=statement.period_start, period_end=statement.period_end,
            opening_balance=statement.opening_balance,
            closing_balance=statement.closing_balance, notes="\n".join(statement.notes),
            account_ref=statement.account_ref[:40], created_by=user)
        suggester = CategorySuggester(account, user)
        taken = []
        # The same movement imported before from another file of the same bank
        # (the PDF statement, then the Excel list): its text may differ a little
        # ("N°" or a space), so a different fingerprint. Same day and amount,
        # each such movement used once, means it is already in the app.
        mine = set(fingerprints(statement.lines))
        imported_before = Counter()
        if statement.lines:
            days = [l.date for l in statement.lines]
            imported_before.update(
                Transaction.objects.filter(account=account, date__gte=min(days), date__lte=max(days))
                .exclude(fingerprint="").exclude(fingerprint__in=mine)
                .values_list("date", "amount"))
        rows = []
        for pos, (line, fp) in enumerate(zip(statement.lines, fingerprints(statement.lines))):
            matched, category_id, suggested = None, None, ""
            if fp in existing:
                action = ImportLine.DUPLICATE
            elif imported_before.get((line.date, line.amount)):
                imported_before[(line.date, line.amount)] -= 1
                action = ImportLine.DUPLICATE
            else:
                matched = _find_manual_match(account, line, taken)
                if matched:
                    action = ImportLine.MATCH
                    taken.append(matched.pk)
                    category_id = matched.category_id
                else:
                    action = ImportLine.NEW
                    category_id, suggested = suggester.suggest_both(line.description)
                if category_id:
                    # Later lines of the same merchant in this statement get it too.
                    suggester.learn(line.description, category_id)
            rows.append(ImportLine(
                batch=batch, position=pos, date=line.date, time=line.time,
                value_date=line.value_date,
                amount=line.amount, description=line.description[:500],
                original_amount=line.original_amount,
                original_currency=line.original_currency or "",
                fingerprint=fp, action=action, matched=matched, category_id=category_id,
                suggested_description=suggested[:255]))
        ImportLine.objects.bulk_create(rows)
        if not rows:
            # A statement without movements (a quiet month): nothing to
            # confirm, it only says the period is covered.
            batch.status = ImportBatch.CONFIRMED
            batch.confirmed_at = timezone.now()
            batch.save(update_fields=["status", "confirmed_at"])
    return batch


@dataclass
class Reconciliation:
    app_balance_before: Decimal       # what the app says just before the statement period
    statement_opening: Decimal | None  # None: the file has no balances (e.g. Hype)
    difference: Decimal | None        # app - statement; 0 means continuous history
    can_set_opening: bool             # the account has nothing before the period


def reconciliation(batch):
    account = batch.account
    first = batch.period_start or batch.lines.order_by("date").first().date
    day_before = first - timedelta(days=1)
    before = account.balance(day_before)
    # Hand-added entries matched by this statement will take the bank's booking
    # date, so the ones dated before the period move into it.
    for line in batch.lines.filter(action=ImportLine.MATCH, matched__date__lte=day_before) \
            .select_related("matched"):
        before -= line.matched.amount
    earlier = account.transactions.filter(date__lte=day_before).exists()
    opening = batch.opening_balance
    return Reconciliation(
        app_balance_before=before,
        statement_opening=opening,
        difference=None if opening is None else before - opening,
        can_set_opening=opening is not None and not earlier,
    )


def confirm(batch, *, user, categories=None, set_opening=False, only=None):
    """Apply the preview. `categories` maps ImportLine id -> Category (or None).

    `only`: the ids of the lines to import now (None = all). The others wait
    in the preview, which stays open until nothing is left (or finish())."""
    if batch.status != ImportBatch.PREVIEW:
        raise ImportRejected("This import has already been confirmed.")
    categories = categories or {}
    account = batch.account
    created = matched = skipped = 0
    first_time = not batch.lines.filter(done=True).exists()

    with db_transaction.atomic():
        if batch.account_ref and not account.bank_ref:
            # Remember the account number: next time the account is found by itself.
            account.bank_ref = normalize_ref(batch.account_ref)
            account.save(update_fields=["bank_ref"])
        if set_opening and first_time and reconciliation(batch).can_set_opening:
            account.opening_balance = batch.opening_balance
            account.opening_date = batch.period_start or account.opening_date
            account.save(update_fields=["opening_balance", "opening_date"])

        # Movements another import added after this preview was made (the
        # same file uploaded twice, both previews confirmed): not added again.
        existing = set(Transaction.objects.filter(account=account).exclude(import_batch=batch)
                       .exclude(fingerprint="").values_list("fingerprint", flat=True))
        for line in batch.lines.select_related("matched"):
            category = categories.get(line.pk, line.category)
            if (line.action == ImportLine.NEW and not line.done and line.fingerprint
                    and line.fingerprint in existing):
                line.action = ImportLine.DUPLICATE
                line.save(update_fields=["action"])
            if line.action == ImportLine.DUPLICATE:
                skipped += 1
                continue
            if line.done or (only is not None and line.pk not in only):
                continue
            line.done = True
            line.category = category
            line.save(update_fields=["done", "category"])
            if line.action == ImportLine.MATCH and line.matched:
                tx = line.matched
                # The bank's booking date and amount win, so the app balance
                # always equals the statement balance at the end of a period.
                tx.date = line.date
                tx.time = line.time or tx.time
                tx.amount = line.amount
                tx.amount_is_estimated = False
                tx.value_date = line.value_date
                tx.bank_description = line.description
                tx.import_batch = batch
                tx.fingerprint = line.fingerprint
                if category and not tx.category:
                    tx.category = category
                tx.save()
                matched += 1
                continue
            tx = Transaction.objects.create(
                account=account, date=line.date, time=line.time, value_date=line.value_date,
                amount=line.amount,
                original_amount=line.original_amount if line.original_amount is not None
                else line.amount,
                original_currency=line.original_currency or account.currency,
                description=line.suggested_description or short_description(line.description),
                bank_description=line.description, category=category,
                created_by=user, import_batch=batch, fingerprint=line.fingerprint)
            created += 1
            if user is not None:
                cash.move(user, tx)          # an ATM withdrawal goes into the cash wallet

        left = sum(1 for l in batch.lines.all() if l.waiting)
        if not left:
            batch.status = ImportBatch.CONFIRMED
            batch.confirmed_at = timezone.now()
            batch.save(update_fields=["status", "confirmed_at"])
    return {"created": created, "matched": matched, "skipped": skipped, "left": left}


def finish(batch):
    """Close a partly imported preview: the lines not imported are left out.
    The same file can be uploaded again later to import them."""
    if batch.status != ImportBatch.PREVIEW:
        return
    batch.status = ImportBatch.CONFIRMED
    batch.confirmed_at = timezone.now()
    batch.save(update_fields=["status", "confirmed_at"])


def accounts_for_import(user):
    return Account.objects.usable_by(user).filter(is_active=True)


@dataclass
class Coverage:
    """What an account has in the app: its movements (first and last day,
    how many) and the periods covered by confirmed statements, with the
    holes between them: `holes` a statement never imported, `quiet` a gap
    where nothing moved (the balance at its end is the balance at its start,
    and the app has no movement in it), e.g. a month the bank sent nothing."""
    account: Account
    first: object
    last: object
    count: int
    statements: list      # [(start, end)] merged, oldest first
    holes: list           # [(start, end)] between them, missing
    files: int = 0        # confirmed statement files
    imported: int = 0     # movements that came from them
    quiet: list = field(default_factory=list)   # [(start, end)] gaps without movements
    # Every statement from the account's opening date (Accounts) to the last
    # one: no hole, the first starts on or before it. `from_zero`: the
    # opening balance is 0, so that is when the account was opened.
    complete: bool = False
    from_zero: bool = False
    # For each hole: the opening balance of the statement right after it
    # (None when that statement does not print one), so the emails of a
    # hole can be checked against it (bank_emails.Gap).
    hole_openings: list = field(default_factory=list)


def coverage(accounts):
    """[Coverage] of `accounts`, by name, for the Import page. Statement
    periods that overlap or follow each other (next day) are joined; only
    confirmed imports with a known period count. An empty statement (a month
    without movements) covers its period and keeps the balance as it was."""
    from django.db.models import Count, Max, Min, Q
    runs, files = {}, Counter()     # account id -> [[start, end, opening, closing]]
    for acct, start, end, opening, closing, n in (
            ImportBatch.objects
            .filter(account__in=accounts, status=ImportBatch.CONFIRMED,
                    period_start__isnull=False, period_end__isnull=False)
            .annotate(n=Count("lines"))
            .order_by("account_id", "period_start")
            .values_list("account_id", "period_start", "period_end", "opening_balance",
                         "closing_balance", "n")):
        files[acct] += 1
        merged = runs.setdefault(acct, [])
        if merged and start <= merged[-1][1] + timedelta(days=1):
            run = merged[-1]
            if end >= run[1]:
                run[1] = end
                # Nothing moved in an empty statement: the balance stays.
                run[3] = closing if (closing is not None or n) else run[3]
            if run[2] is None and run[4]:          # only empty statements so far
                run[2] = opening
            run[4] = run[4] and not n
        else:
            merged.append([start, end, opening, closing, not n])
    rows = []
    for a in (accounts.annotate(first=Min("transactions__date"), last=Max("transactions__date"),
                                n=Count("transactions"),
                                imported=Count("transactions", filter=Q(
                                    transactions__import_batch__isnull=False)))
              .order_by("name")):
        merged = runs.get(a.pk, [])
        holes, quiet, openings = [], [], []
        if merged and a.opening_date and a.opening_date < merged[0][0]:
            # From the opening date to the first statement: none imported,
            # unless the first one opens with the account's opening balance
            # and the app has nothing in those days.
            gap = (a.opening_date, merged[0][0] - timedelta(days=1))
            if (merged[0][2] is not None and merged[0][2] == a.opening_balance
                    and not a.transactions.filter(date__range=gap).exists()):
                quiet.append(gap)
            else:
                holes.append(gap)
                openings.append(merged[0][2])
        for prev, nxt in zip(merged, merged[1:]):
            gap = (prev[1] + timedelta(days=1), nxt[0] - timedelta(days=1))
            same = prev[3] is not None and prev[3] == nxt[2]
            if same and not a.transactions.filter(date__range=gap).exists():
                quiet.append(gap)
            else:
                holes.append(gap)
                openings.append(nxt[2])
        rows.append(Coverage(a, a.first, a.last, a.n, [(r[0], r[1]) for r in merged], holes,
                             files[a.pk], a.imported, quiet,
                             complete=bool(merged) and not holes and bool(a.opening_date),
                             from_zero=not a.opening_balance, hole_openings=openings))
    return rows
