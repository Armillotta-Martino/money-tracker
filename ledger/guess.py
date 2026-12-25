"""AI category suggestions for movements without a category (Review).

The AI of .env (ai.py) reads the bank text, amount, account and date of each
uncategorised movement and proposes one of the app's specific categories,
helped by examples of how this person filed earlier movements of the same
accounts. Each answer is stored once (CategoryGuess); nothing changes on the
movement until the user presses *Use* (one) or *Use all AI suggestions* on
Review.

- `make(transactions)` asks the AI, in small batches; used by the
  `guess_categories` command (cron) and by the Review button (a background
  thread, `make_later`).
- Movements linked as a transfer, or with a "like before" answer from
  suggest.py, are not sent: they already have a better answer.
"""

import logging
import re
import threading

from django.db import transaction as db

log = logging.getLogger(__name__)

BATCH = 20            # movements per AI request
EXAMPLES = 60         # earlier filed movements shown to the AI as examples
MAX_PER_RUN = 200     # movements per command run or button press

SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"i": {"type": "integer"},
                       "category_id": {"type": ["integer", "null"]},
                       "description": {"type": "string"},
                       "sure": {"type": "boolean"}},
        "required": ["i", "category_id", "description", "sure"],
        "additionalProperties": False}}},
    "required": ["items"],
    "additionalProperties": False,
}


def waiting(qs):
    """The movements of `qs` that could get a suggestion: no category, not a
    linked transfer, no suggestion yet."""
    return (qs.filter(category__isnull=True, transfer_peer__isnull=True, guess__isnull=True)
            .select_related("account"))


# A payee that is a person ("นาย ...", "น.ส. ...", "MS. ..."): a transfer to
# someone, whatever it paid for.
PERSON = re.compile(r"(?i)\s*(นาย|นาง|น\.ส\.|นางสาว|mr\.?|mrs\.?|ms\.?|miss)\s")

def _text(tx, size):
    """The bank text, with who was paid first when the bank's email said it
    (bank_emails.py): "PMT. PROMPTPAY mPhone" alone says nothing."""
    text = " ".join((tx.bank_description or tx.description or "").split())
    if tx.payee:
        text = f"{tx.payee} ({text})"
    return text[:size]


def _line(tx):
    text = _text(tx, 160)
    return (f"{text} | {tx.amount.normalize():f} {tx.account.currency} | "
            f"{tx.account.name} | {tx.date.isoformat()}")


def _to_person(tx):
    """A transfer to someone (PromptPay to a name, K PLUS to an account):
    what it paid for is a guess, never sure."""
    text = (tx.bank_description or "").lower()
    return ("transfer withdrawal" in text or "transfer to" in text
            or bool(PERSON.match(tx.payee or "")))


def _examples(account_ids):
    """Earlier movements of these accounts that the user filed, one per bank
    text, newest first: "text | amount -> category id"."""
    from .models import Transaction
    seen, out = set(), []
    rows = (Transaction.objects.filter(account_id__in=account_ids, category__isnull=False,
                                       category__parent__isnull=False)
            .exclude(bank_description="", description="")
            .select_related("account").order_by("-date", "-id")[:3000])
    for t in rows:
        text = _text(t, 80)
        key = text[:40].lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(f"{text} | {t.amount.normalize():f} {t.account.currency} -> {t.category_id}")
        if len(out) >= EXAMPLES:
            break
    return out


def _ask(batch, categories, examples):
    from . import ai
    system = (
        "You file the movements of a personal finance app (a couple living in Thailand and "
        "Italy; Thai banks: PromptPay / K PLUS / QR payments to shops and people) into the "
        "app's categories.\n"
        "For each movement give:\n"
        "- category_id: the id of the best category below, or null if you cannot tell "
        "(e.g. a transfer to a private person with no hint of what it was for).\n"
        "- description: a short readable name of the shop or payee, in Latin letters "
        "(max 40 characters), e.g. '7-Eleven', 'PTT petrol station', 'Grab'; empty if "
        "there is none.\n"
        "- sure: true only when the text clearly says what it was (a known shop, a "
        "petrol station, a supermarket, a restaurant); never for a transfer to a person.\n"
        "A transfer to a private person of more than 1000 (THB or similar) gets null, "
        "unless the same name appears in the examples.\n"
        "Money out is negative, money in positive. Follow how this person filed similar "
        "movements in the examples.\n"
        "Categories (id: general › specific):\n" + "\n".join(categories) +
        "\nExamples of their earlier choices (text | amount -> category id):\n" +
        ("\n".join(examples) or "(none)") +
        "\nReturn one item per input, with the same i."
    )
    user = "\n".join(f"{n}: {_line(t)}" for n, t in enumerate(batch))
    return ai.ask_json(system, user, SCHEMA, max_tokens=max(2000, 120 * len(batch)))


def make(transactions, background=False):
    """Ask the AI for the movements given (those `waiting`). Returns how many
    suggestions were stored. Raises ai.RateLimited / ai.Reserved."""
    from . import ai
    from .models import Category, CategoryGuess
    from .suggest import like_before
    if not ai.enabled():
        return 0
    txs = [t for t in transactions if t.category_id is None and not t.transfer_peer_id][:MAX_PER_RUN]
    if not txs:
        return 0
    cats = {c.pk: c for c in Category.objects.specific()}
    categories = [f"{pk}: {c}" for pk, c in sorted(cats.items(), key=lambda kv: str(kv[1]))]
    examples = _examples({t.account_id for t in txs})
    stored = 0
    for start in range(0, len(txs), BATCH):
        if background and not ai.background_allowed():
            raise ai.Reserved("kept for voice entry")
        batch = txs[start:start + BATCH]
        # "Like before" answers come from the user's own choices: better than a guess.
        owner = batch[0].created_by
        liked = like_before(owner, batch) if owner else {}
        answer = _ask(batch, categories, examples)
        for item in answer.get("items", []):
            n = item.get("i")
            if not (isinstance(n, int) and 0 <= n < len(batch)):
                continue
            tx = batch[n]
            if tx.pk in liked and not liked[tx.pk].mixed:      # mixed: the AI may still help
                continue
            cat = cats.get(item.get("category_id"))
            to_person = _to_person(tx)
            # Kept also without a category: not asked again (a payment to a person).
            CategoryGuess.objects.update_or_create(transaction=tx, defaults={
                "category": cat, "sure": bool(item.get("sure")) and cat is not None and not to_person,
                "description": (item.get("description") or "").strip()[:60],
                "engine": ai.engine()})
            stored += cat is not None
    return stored


def make_later(transactions):
    """`make` in a small background thread (Review's button): the page does
    not wait for the AI."""
    ids = [t.pk for t in transactions][:MAX_PER_RUN]
    if not ids:
        return

    def work():
        from django.db import connection

        from . import ai
        from .models import Transaction
        try:
            make(list(Transaction.objects.filter(pk__in=ids).select_related("account", "created_by")
                      .order_by("-date")), background=True)
        except ai.RateLimited as e:
            log.info("AI category suggestions stopped by the AI limit: %s", e)
        except ai.AIError as e:
            log.warning("AI category suggestions failed: %s", e)
        except Exception:
            log.exception("AI category suggestions failed")
        finally:
            connection.close()

    db.on_commit(lambda: threading.Thread(target=work, daemon=True).start())


def use(guess):
    """Give the movement the suggested category (and the shop name, when the
    movement has no description of its own). Returns True if changed."""
    from .suggest import _mine
    tx = guess.transaction
    if guess.category_id is None:
        return False
    fields = []
    if tx.category_id != guess.category_id:
        tx.category_id = guess.category_id
        fields.append("category")
    if guess.description and not _mine(tx.description, tx.bank_description):
        tx.description = guess.description
        fields.append("description")
    if fields:
        tx.save(update_fields=fields)
    guess.delete()
    return bool(fields)
