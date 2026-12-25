"""Transfers between the household's own accounts.

Money moved from one own account to another (Fineco -> Remitly -> Bangkok
Bank, KBank -> BBL, cash withdrawals...) is neither spending nor income.
Each transfer has two legs: money out of one account, money in to another.

The app *suggests* pairs and the user confirms them. A confirmed pair is
linked (`Transaction.transfer_peer` on both legs) and both legs get the
transfer category, *Banks › Giroconto* (transfer_category), which the
reports leave out. There is one such category: a leg that already has a
category marked as a transfer keeps it.

How a pair is found
- Out leg and in leg in two different accounts the user can see, at least
  one of which the user can use (own or shared).
- The in leg arrives from 1 day before to 5 days after the out leg. The
  day counted is the day the money really moved: a card payment's bank text
  may carry it ("Data Operazione 16/07/26" at Fineco, which books the
  payment 2-4 days later, after Bangkok Bank has already received it).
- Same currency: exactly the same amount.
- Different currency: the amount received is 90%-102% of the amount sent at
  the market rate of that day (fees and the provider's rate cost a bit).
- Only legs without a category, or already in a transfer category, or sent
  through a money-transfer service (Remitly, Western Union, Wise): those were
  often given a spending category such as "Withdraw" back when the receiving
  account was not in the app.
- Words such as "transfer", "bonifico", "Remitly", "โอน", or the last four
  digits of the other account's number, make the suggestion stronger.
- Each leg is used in one suggestion at most (best score first). Pairs the
  user dismissed are never suggested again.

Privacy: a user only gets suggestions among accounts they can see, and the
page never shows a linked account the viewer cannot see. The admin reviews
them on the Review page and may link any pair of accounts he can see.

Speed: the pairs are kept between page views for 10 minutes (`candidate_count`
for the Overview, `cached_candidates` for Review); `data_stamp()` changes with
any movement saved, deleted or imported, and is also used by suggest.py.
"""

import bisect
import re
import time
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db import transaction as db
from django.db.models import Count, Max, Q
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from . import fx
from .models import Account, Category, Transaction, TransferDismissal

DAYS_BEFORE = 1
DAYS_AFTER = 5
# How long a bank may take to book a card payment; an operation date further
# back than this is not trusted.
BOOKING_LAG = 10
_OPERATION_DATE = re.compile(r"data\s+operazione\s*:?\s*(\d{1,2})/(\d{1,2})/(\d{2,4})", re.I)
FX_LOW = Decimal("0.90")
FX_HIGH = Decimal("1.02")
MIN_SCORE = 40
# Same amount on the same day, and an account number or transfer words in the
# text: safe to link all at once (Review, "Link the sure ones").
SURE_SCORE = 85
# Money-transfer services: a leg through them may be a transfer even when it
# already has a category.
SERVICES = r"remitly|western ?union|\bwise\b|transferwise"

KEYWORDS = (
    "transfer", "trf", "bonifico", "giroconto", "giro conto", "ricarica",
    "remitly", "wise", "western union", "top up", "topup", "withdrawal to",
    "deposit from", "โอน",
)

# The category given to both legs of a confirmed transfer (Banks › …).
# Until December 2026 there were two: "Movement" from the Sheets and
# "Between own accounts" made by the app; migration 0038 merged them.
TRANSFER_CATEGORY = {
    "name_en": "Transfer between own accounts",
    "name_it": "Giroconto",
    "name_th": "โอนระหว่างบัญชีตัวเอง",
    "icon": "🔁",
}


def transfer_category():
    """The one transfer category, Banks › Giroconto: the specific category
    under Banks marked as an internal transfer (the most used, if ever more
    than one), created when there is none."""
    from django.db.models import Count
    parent = Category.objects.filter(parent=None, name_en="Banks").first()
    found = (Category.objects.filter(parent=parent, is_internal_transfer=True)
             .annotate(n=Count("transaction")).order_by("-n", "pk").first())
    if found:
        return found
    return Category.objects.create(parent=parent, counts_as_spending=False,
                                   is_internal_transfer=True, **TRANSFER_CATEGORY)


def _is_transfer_category(cat):
    return cat is not None and (cat.is_internal_transfer
                                or (cat.parent is not None and cat.parent.is_internal_transfer))


@dataclass
class Candidate:
    out_tx: Transaction
    in_tx: Transaction
    score: int
    days: int                 # in leg date - out leg date
    ratio: Decimal | None     # received / expected at market rate (other currency)
    reason: str               # "keyword", "account number" or ""

    @property
    def same_currency(self):
        return self.ratio is None

    @property
    def days_apart(self):
        return abs(self.days)

    @property
    def received_percent(self):
        return None if self.ratio is None else (self.ratio * 100).quantize(Decimal("0.1"))


def moved_on(tx):
    """The day the money moved: the operation date in the bank text when
    there is one (and it is at most BOOKING_LAG days before), else the date."""
    m = _OPERATION_DATE.search(tx.bank_description or "")
    if m:
        d, mo, y = (int(g) for g in m.groups())
        try:
            when = date(y + 2000 if y < 100 else y, mo, d)
        except ValueError:
            when = None
        if when and 0 <= (tx.date - when).days <= BOOKING_LAG:
            return when
    return tx.date


def _text(tx):
    return f"{tx.description} {tx.bank_description}".lower()


def _last_digits(account):
    ref = "".join(ch for ch in account.bank_ref if ch.isdigit())
    return ref[-4:] if len(ref) >= 4 else None


class _Rates:
    def __init__(self):
        self._cache = {}

    def expected(self, amount, from_ccy, to_ccy, on_date):
        key = (from_ccy, to_ccy, on_date)
        if key not in self._cache:
            try:
                self._cache[key] = fx.rate_on(from_ccy, to_ccy, on_date)
            except fx.RateNotFound:
                self._cache[key] = None
        rate = self._cache[key]
        return None if rate is None else amount * rate


def _score(out_tx, in_tx, rates):
    sent = -out_tx.amount
    received = in_tx.amount
    out_ccy, in_ccy = out_tx.account.currency, in_tx.account.currency
    ratio = None
    if out_ccy == in_ccy:
        if sent != received:
            return None
        score = 60
    else:
        expected = rates.expected(sent, out_ccy, in_ccy, moved_on(out_tx))
        if not expected:
            return None
        ratio = (received / expected).quantize(Decimal("0.0001"))
        if not FX_LOW <= ratio <= FX_HIGH:
            return None
        score = 50 - int(abs(1 - ratio) * 300)

    days = (moved_on(in_tx) - moved_on(out_tx)).days
    score -= 5 * abs(days)

    reason = ""
    texts = _text(out_tx) + " " + _text(in_tx)
    in_digits, out_digits = _last_digits(in_tx.account), _last_digits(out_tx.account)
    if (in_digits and in_digits in _text(out_tx)) or (out_digits and out_digits in _text(in_tx)):
        score += 30
        reason = "account number"
    elif any(k in texts for k in KEYWORDS):
        score += 25
        reason = "keyword"
    if score < MIN_SCORE:
        return None
    return Candidate(out_tx, in_tx, score, days, ratio, reason)


def _open_legs(accounts):
    """Transactions that may still be one side of a transfer."""
    return (Transaction.objects
            .filter(account__in=accounts, transfer_peer__isnull=True)
            .filter(Q(category__isnull=True)
                    | Q(category__is_internal_transfer=True)
                    | Q(category__parent__is_internal_transfer=True)
                    | Q(bank_description__iregex=SERVICES))
            .exclude(amount=0)
            .select_related("account", "category", "category__parent"))


# -- Kept between page views ------------------------------------------------------------
# Finding the pairs takes most of a second on the Pi, and the Overview (the
# count) and Review (the first 30) show them on every visit, so the pairs are
# kept for 10 minutes. Any saved or deleted movement or dismissal changes the
# key (and so do new rows added in bulk by an import: the number of movements
# and the highest id are in it). The movements themselves are read fresh.

_VERSION_KEY = "transfers:version"


@receiver(post_save, sender=Transaction)
@receiver(post_delete, sender=Transaction)
@receiver(post_save, sender=TransferDismissal)
@receiver(post_delete, sender=TransferDismissal)
def _movements_changed(**kwargs):
    movements_changed()


def movements_changed():
    """Make data_stamp() new. Also called after bulk .update()s, which send
    no signal. The time, not a counter: the file cache's incr() puts the key
    back to a 5-minute expiry, so a counter fell back to 0 and repeated an
    earlier stamp, bringing back lists saved before the change."""
    cache.set(_VERSION_KEY, time.time_ns(), None)


def data_stamp():
    """Changes whenever a movement or dismissal is saved, deleted or added in
    bulk: part of the key of everything kept between page views."""
    stats = Transaction.objects.aggregate(n=Count("id"), last=Max("id"))
    return f"{cache.get(_VERSION_KEY, 0)}:{stats['n']}:{stats['last']}"


def _cached_pairs(user):
    """find_candidates(user) as (out id, in id, score, days, ratio, reason),
    kept for 10 minutes while nothing changes."""
    key = f"transfers:pairs:{user.pk}:{data_stamp()}"
    pairs = cache.get(key)
    if pairs is None:
        pairs = [(c.out_tx.pk, c.in_tx.pk, c.score, c.days, c.ratio, c.reason)
                 for c in find_candidates(user)]
        cache.set(key, pairs, 600)
    return pairs


def candidate_count(user):
    """len(find_candidates(user)), for the Overview."""
    return len(_cached_pairs(user))


def sure_count(user):
    """How many suggestions link_sure would link."""
    return sum(1 for p in _cached_pairs(user) if p[2] >= SURE_SCORE)


def cached_candidates(user, limit):
    """(the first `limit` suggestions, how many in all), as find_candidates
    gives them, with the movements read fresh."""
    pairs = _cached_pairs(user)
    first = pairs[:limit]
    ids = {pk for p in first for pk in p[:2]}
    txs = Transaction.objects.select_related("account").in_bulk(ids)
    result = [Candidate(txs[o], txs[i], score, days, ratio, reason)
              for o, i, score, days, ratio, reason in first if o in txs and i in txs]
    return result, len(pairs)


def find_candidates(user, since=None):
    """Suggested transfer pairs for `user`, newest first."""
    accounts = list(Account.objects.visible_to(user))
    # The admin checks every pair he can see (Review page); the others only
    # pairs where one of the two accounts is theirs or shared.
    usable = ({a.pk for a in accounts} if user.is_staff
              else {a.pk for a in Account.objects.usable_by(user)})
    legs = _open_legs(accounts)
    if since is not None:
        legs = legs.filter(date__gte=since - timedelta(days=DAYS_BEFORE + BOOKING_LAG))
    outs, ins = [], []
    for tx in legs:
        (outs if tx.amount < 0 else ins).append(tx)
    ins.sort(key=moved_on)
    in_dates = [moved_on(t) for t in ins]
    dismissed = set(TransferDismissal.objects.values_list("out_tx_id", "in_tx_id"))

    rates = _Rates()
    scored = []
    for o in outs:
        if since is not None and o.date < since:
            continue
        when = moved_on(o)
        lo = bisect.bisect_left(in_dates, when - timedelta(days=DAYS_BEFORE))
        hi = bisect.bisect_right(in_dates, when + timedelta(days=DAYS_AFTER))
        for i in ins[lo:hi]:
            if i.account_id == o.account_id or (o.pk, i.pk) in dismissed:
                continue
            if o.account_id not in usable and i.account_id not in usable:
                continue
            c = _score(o, i, rates)
            if c is not None:
                scored.append(c)

    # Best pairs first; each leg is used once.
    scored.sort(key=lambda c: (-c.score, abs(c.days), c.out_tx.pk))
    used, result = set(), []
    for c in scored:
        if c.out_tx.pk in used or c.in_tx.pk in used:
            continue
        used.update((c.out_tx.pk, c.in_tx.pk))
        result.append(c)
    result.sort(key=lambda c: (c.out_tx.date, c.out_tx.pk), reverse=True)
    return result


# Linking by hand (a movement's edit page): how far apart the two legs may be,
# and how many movements are offered.
MANUAL_DAYS = 21
MANUAL_LIMIT = 12


@dataclass
class ManualOption:
    tx: Transaction           # the other leg
    days: int                 # its day - this movement's day (days the money moved)
    off: Decimal | None       # how far its amount is from the expected one, in %; None: no rate


def manual_options(user, tx, days=MANUAL_DAYS, limit=MANUAL_LIMIT):
    """Movements that could be the other leg of `tx`, for linking by hand:
    in another account the user can see, going the other way, not linked yet,
    up to `days` days apart; any category and any amount. Closest amount
    first (at that day's rate for another currency), then closest day."""
    if tx.transfer_peer_id or not tx.amount:
        return []
    accounts = Account.objects.visible_to(user)
    if not user.is_staff and not Account.objects.usable_by(user).filter(pk=tx.account_id).exists():
        accounts = accounts.filter(pk__in=Account.objects.usable_by(user).values("pk"))
    when = moved_on(tx)
    others = (Transaction.objects
              .filter(account__in=accounts, transfer_peer__isnull=True,
                      date__gte=when - timedelta(days=days),
                      date__lte=when + timedelta(days=days + BOOKING_LAG))
              .exclude(account_id=tx.account_id))
    others = others.filter(amount__gt=0) if tx.amount < 0 else others.filter(amount__lt=0)
    rates = _Rates()
    found = []
    for o in others.select_related("account", "category", "category__parent"):
        apart = (moved_on(o) - when).days
        if abs(apart) > days:
            continue
        if o.account.currency == tx.account.currency:
            expected = abs(tx.amount)
        else:
            expected = rates.expected(abs(tx.amount), tx.account.currency,
                                      o.account.currency, min(when, moved_on(o)))
        off = (None if not expected else
               ((abs(o.amount) - expected) / expected * 100).quantize(Decimal("0.1")))
        found.append(ManualOption(o, apart, off))
    found.sort(key=lambda m: (m.off is None, abs(m.off or 0), abs(m.days), m.tx.pk))
    return found[:limit]


class NotAllowed(Exception):
    pass


def _check(user, *txs):
    visible = Transaction.objects.visible_to(user).filter(pk__in=[t.pk for t in txs])
    if visible.count() != len(txs):
        raise NotAllowed("transaction not visible")
    if user.is_staff:
        return                      # the admin may link any pair he can see
    usable = set(Account.objects.usable_by(user).values_list("pk", flat=True))
    if not any(t.account_id in usable for t in txs):
        raise NotAllowed("no usable account")


@db.atomic
def link(user, out_tx, in_tx):
    """Confirm that `out_tx` and `in_tx` are the two legs of one transfer."""
    _check(user, out_tx, in_tx)
    out_tx.refresh_from_db()
    in_tx.refresh_from_db()
    if not (out_tx.amount < 0 < in_tx.amount) or out_tx.account_id == in_tx.account_id:
        raise NotAllowed("not a pair")
    if out_tx.transfer_peer_id or in_tx.transfer_peer_id:
        raise NotAllowed("already linked")
    cat = transfer_category()
    for tx, peer in ((out_tx, in_tx), (in_tx, out_tx)):
        tx.transfer_peer = peer
        if not _is_transfer_category(tx.category):
            tx.category = cat
        tx.save(update_fields=["transfer_peer", "category"])


def other_side_accounts(user, tx):
    """Accounts where the other side of `tx` can be created (edit page:
    "Moved to another account"): usable, active, not its own."""
    return Account.objects.usable_by(user).filter(is_active=True).exclude(pk=tx.account_id)


@db.atomic
def create_other_side(user, tx, account, amount=None):
    """`tx` was money moved to (or, money in, from) `account`, whose movement
    is not in the app (e.g. an ATM withdrawal into the cash wallet): create it
    and link the two. `amount` is what arrived (or left) there, positive, in
    its currency; else the same amount, the amount paid in that currency, or
    that day's market rate (marked as estimated). Returns the new movement."""
    tx = Transaction.objects.select_for_update().get(pk=tx.pk)
    usable = Account.objects.usable_by(user)
    if (not usable.filter(pk=tx.account_id).exists() or not usable.filter(pk=account.pk).exists()
            or account.pk == tx.account_id or tx.transfer_peer_id or not tx.amount):
        raise NotAllowed("not possible")
    sign = 1 if tx.amount < 0 else -1               # the other way round
    estimated = False
    if amount is not None:
        value = Decimal(amount).quantize(account.quantum)
    elif account.currency == tx.account.currency:
        value = abs(tx.amount)
    elif tx.original_currency == account.currency and tx.original_amount:
        value = abs(tx.original_amount)             # e.g. baht from a euro card
    else:
        value = (abs(tx.amount) * fx.rate_on(tx.account.currency, account.currency, tx.date)
                 ).quantize(account.quantum)
        estimated = True
    other = Transaction.objects.create(
        account=account, date=tx.date, amount=sign * value, original_amount=sign * value,
        original_currency=account.currency, amount_is_estimated=estimated,
        description=f"{'←' if sign > 0 else '→'} {tx.account.name}", created_by=user)
    out_tx, in_tx = (tx, other) if sign > 0 else (other, tx)
    link(user, out_tx, in_tx)
    return other


def link_sure(user):
    """Link every suggestion with SURE_SCORE or more. Returns how many."""
    n = 0
    for c in find_candidates(user):
        if c.score < SURE_SCORE:
            continue
        try:
            link(user, c.out_tx, c.in_tx)
        except NotAllowed:
            continue
        n += 1
    return n


@db.atomic
def unlink(user, tx):
    """Undo a confirmed transfer. The legs go back to "no category" if they
    had the transfer category, except the Google Sheets' rows: there the
    category was chosen by hand (Trasferimenti) and stays."""
    peer = tx.transfer_peer
    _check(user, *([tx, peer] if peer else [tx]))
    cat = transfer_category()
    for leg in filter(None, (tx, peer)):
        leg.transfer_peer = None
        if leg.category_id == cat.pk and not leg.source.startswith("sheets"):
            leg.category = None
        leg.save(update_fields=["transfer_peer", "category"])


def dismiss(user, out_tx, in_tx):
    """Remember that this pair is not a transfer."""
    _check(user, out_tx, in_tx)
    TransferDismissal.objects.get_or_create(out_tx=out_tx, in_tx=in_tx,
                                            defaults={"dismissed_by": user})


def linked_pairs(user, limit=30):
    """Recently confirmed transfers where the user can see both legs."""
    visible = Account.objects.visible_to(user)
    return list(Transaction.objects
                .filter(amount__lt=0, account__in=visible,
                        transfer_peer__isnull=False, transfer_peer__account__in=visible)
                .select_related("account", "transfer_peer", "transfer_peer__account")
                [:limit])
