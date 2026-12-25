"""Cash wallets: money taken at an ATM is not spent yet.

A wallet is an account of type Cash (Accounts › new account). From its
opening date:

- an ATM withdrawal on a bank account ("Cash Withdrawal ATM", "CASH W/D ATM",
  "Cardless ATM", "Prelevamento") is a transfer from the bank to the wallet:
  the import (or *Move the ATM withdrawals here*) adds the money to the
  wallet and links the two legs, so it is not counted as spending;
- what is paid in cash is added on the wallet (New transaction, voice), with
  its category;
- what nobody wrote down is found by counting the wallet (*Count the cash*):
  the difference from the app's balance is recorded as Cash › Not tracked,
  which counts as spending. So the totals are right even when not every
  coffee is typed in, and every cash payment typed in keeps its category.

Withdrawals before the wallet's opening date stay as they are (spending).
"""

import re
from decimal import Decimal

from django.db import transaction as db
from django.db.models import Q

from .models import Account, Category, Transaction

# Words of the banks for a cash withdrawal (fees for the card are not one).
ATM = re.compile(r"cash withdrawal|cash w/d|cardless (withd|atm)|prelevamento|prelievo"
                 r"|ถอนเงินสด", re.IGNORECASE)
ATM_SQL = r"cash withdrawal|cash w/d|cardless (withd|atm)|prelevamento|prelievo|ถอนเงินสด"
NOT_ATM = re.compile(r"\bfee\b|commission|commissione", re.IGNORECASE)

CASH_CATEGORY = {"name_en": "Cash", "name_it": "Contanti", "name_th": "เงินสด", "icon": "💵"}
NOT_TRACKED = {"name_en": "Not tracked", "name_it": "Non tracciati", "name_th": "ไม่ได้บันทึก",
               "icon": "💵"}


def is_atm(tx):
    text = f"{tx.bank_description} {tx.description}"
    return tx.amount < 0 and bool(ATM.search(text)) and not NOT_ATM.search(text)


def _movable(qs):
    """Not linked yet, and with no category or Banks › Withdraw (what the
    Sheets used): a withdrawal the user filed under something else stays."""
    return (qs.filter(transfer_peer__isnull=True, amount__lt=0)
            .filter(Q(category__isnull=True)
                    | Q(category__name_en="Withdraw", category__parent__name_en="Banks")))


def wallets(user):
    return Account.objects.usable_by(user).filter(kind=Account.CASH, is_active=True)


def _cash_currency(tx):
    """The currency the ATM gave: the original one (a Fineco card in Thailand
    gives baht), else the account's."""
    return tx.original_currency or tx.account.currency


def wallet_for(user, tx):
    """The wallet an ATM withdrawal goes to: active, same currency, open on that
    day; the one of the bank account's owner first, then a shared one."""
    found = list(wallets(user).filter(currency=_cash_currency(tx), opening_date__lte=tx.date)
                 .exclude(pk=tx.account_id))
    found.sort(key=lambda w: (w.owner_id != tx.account.owner_id,
                              w.visibility != Account.SHARED, w.sort_order, w.pk))
    return found[0] if found else None


@db.atomic
def move(user, tx, wallet=None):
    """Make the ATM withdrawal `tx` a transfer into the wallet. Returns the new
    wallet movement, or None when it is not one to move."""
    from . import transfers
    if tx.account.kind == Account.CASH or tx.transfer_peer_id or not is_atm(tx):
        return None
    if not _movable(Transaction.objects.filter(pk=tx.pk)).exists():
        return None
    wallet = wallet or wallet_for(user, tx)
    if wallet is None or wallet.opening_date > tx.date:
        return None
    if wallet.currency == tx.account.currency:
        amount = -tx.amount
    elif tx.original_currency == wallet.currency and tx.original_amount:
        amount = -tx.original_amount
    else:
        return None
    cash_in = Transaction.objects.create(
        account=wallet, date=tx.date, amount=amount, original_amount=amount,
        original_currency=wallet.currency, description=f"ATM – {tx.account.name}",
        created_by=user)
    transfers.link(user, tx, cash_in)
    return cash_in


def waiting(user, wallet):
    """ATM withdrawals since the wallet's opening date that could go into it."""
    banks = Account.objects.usable_by(user).exclude(kind=Account.CASH)
    qs = _movable(Transaction.objects.filter(account__in=banks, date__gte=wallet.opening_date,
                                             bank_description__iregex=ATM_SQL)
                  .select_related("account"))
    return [tx for tx in qs if is_atm(tx) and wallet_for(user, tx) == wallet]


def move_all(user, wallet):
    """Move every waiting withdrawal into the wallet. Returns how many."""
    return sum(1 for tx in waiting(user, wallet) if move(user, tx, wallet))


def not_tracked_category():
    parent, _ = Category.objects.get_or_create(
        parent=None, name_en=CASH_CATEGORY["name_en"],
        defaults={**CASH_CATEGORY, "counts_as_spending": True})
    cat, _ = Category.objects.get_or_create(
        parent=parent, name_en=NOT_TRACKED["name_en"],
        defaults={**NOT_TRACKED, "counts_as_spending": True})
    return cat


@db.atomic
def count(user, wallet, counted, on_date):
    """The wallet holds `counted` at the end of `on_date`: record the
    difference from the app's balance as Cash › Not tracked (money out when
    less was found, in when more). Returns the movement, or None when equal."""
    counted = Decimal(counted).quantize(wallet.quantum)
    diff = counted - wallet.balance(on_date)
    if not diff:
        return None
    return Transaction.objects.create(
        account=wallet, date=on_date, amount=diff, original_amount=diff,
        original_currency=wallet.currency, category=not_tracked_category(),
        description=f"Cash count: {counted:,.2f} {wallet.currency}", created_by=user)
