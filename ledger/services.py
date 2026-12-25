"""Business logic, kept out of the views so it can be tested directly."""

from decimal import Decimal

from django.db import IntegrityError, transaction

from . import fx
from .models import Transaction


def add_transaction(*, user, account, date, direction, amount, currency,
                    charged_amount=None, category=None, description="",
                    client_uuid=None, spent_by_id=None, shared_expense=False):
    """Create a transaction from the quick-add form.

    - `amount` is what was paid, always positive, in `currency`.
    - `direction` is "out" (expense) or "in" (income); it sets the sign.
    - If `currency` differs from the account currency, `charged_amount`
      (what the bank took, positive, in the account currency) is used when
      given; otherwise the amount is estimated with the market rate and
      marked as estimated, to be replaced when the statement is imported.
    - `client_uuid` makes the call safe to repeat: the same uuid returns the
      existing transaction instead of creating a second one.
    """
    if client_uuid:
        existing = Transaction.objects.filter(client_uuid=client_uuid).first()
        if existing:
            return existing, False

    sign = Decimal("-1") if direction == "out" else Decimal("1")
    amount = Decimal(amount)

    if currency == account.currency:
        account_amount, estimated = amount, False
    elif charged_amount is not None:
        account_amount, estimated = Decimal(charged_amount), False
    else:
        # Rounded like the account: cents, or 8 decimals for a crypto account.
        account_amount = (amount * fx.rate_on(currency, account.currency, date)).quantize(
            account.quantum)
        estimated = True

    if category is None and description:
        # A shop seen before keeps its category ("McDonald" -> Fast food).
        from .suggest import category_for
        category = category_for(user, description)

    fields = dict(
        account=account,
        date=date,
        amount=sign * account_amount,
        original_amount=sign * amount,
        original_currency=currency,
        amount_is_estimated=estimated,
        category=category,
        description=description,
        created_by=user,
        spent_by_id=spent_by_id,          # someone else spent it (e.g. with my card)
        shared_expense=shared_expense,
    )
    if client_uuid:
        fields["client_uuid"] = client_uuid
    try:
        with transaction.atomic():
            return Transaction.objects.create(**fields), True
    except IntegrityError:
        # Two identical offline submissions arrived at the same moment.
        return Transaction.objects.get(client_uuid=client_uuid), False


def add_transfer(*, user, from_account, to_account, date, amount, currency,
                 charged_amount=None, received_amount=None, description="",
                 client_uuid=None):
    """Money moved between two own accounts, from the quick-add form: both
    movements at once, linked, with the transfer category (Banks ›
    Giroconto), so neither counts as spending or income.

    - The money out of `from_account` is made like an expense
      (`add_transaction`): `amount` in `currency`, `charged_amount` when the
      bank took it in another currency, else estimated.
    - The money into `to_account` is `received_amount` (in its currency)
      when given; else the amount sent when the currency is the same, or
      the amount at that day's market rate, marked as estimated.
    - When the statements are imported, each side is matched like any entry
      added by hand (same account, amount, a few days apart) and gets the
      bank's real amount: no duplicates, and the link stays.
    - `client_uuid` (the money out) makes it safe to send twice.

    Returns (money out, money in, created)."""
    from . import transfers

    cat = transfers.transfer_category()
    with transaction.atomic():
        out_tx, created = add_transaction(
            user=user, account=from_account, date=date, direction="out", amount=amount,
            currency=currency, charged_amount=charged_amount, category=cat,
            description=description or f"→ {to_account.name}", client_uuid=client_uuid)
        if not created:
            return out_tx, out_tx.transfer_peer, False
        if received_amount is not None:
            received, estimated = Decimal(received_amount), False
        elif to_account.currency == currency:
            received, estimated = Decimal(amount), False
        elif to_account.currency == from_account.currency:
            received, estimated = -out_tx.amount, out_tx.amount_is_estimated
        else:
            received = (Decimal(amount) * fx.rate_on(currency, to_account.currency, date)).quantize(
                to_account.quantum)
            estimated = True
        in_tx = Transaction.objects.create(
            account=to_account, date=date, amount=received, original_amount=received,
            original_currency=to_account.currency, amount_is_estimated=estimated,
            category=cat, description=description or f"← {from_account.name}",
            created_by=user)
        transfers.link(user, out_tx, in_tx)
        out_tx.refresh_from_db()
    return out_tx, in_tx, True
