"""Category (and description) from earlier movements.

Used by the bank import, the New transaction form and voice entry, so a shop
seen once is recognised everywhere:

- import: the same bank text as before ("SMOOTHIE CORNER 12/03") gets the
  category *and* the description given last time ("Smoothie at Corner");
- typed or spoken entries: "McDonald" finds an earlier "McDonald" entry, or a
  bank line like "MCDONALDS CENTRAL", and takes its category;
- "Like before" (`like_before`, Review and the edit page): a movement already
  in the app without a category gets the choices given to earlier movements
  with the same bank text (or description), most used first. Only suggested:
  the user taps one ("Use", or "Use for all" the alike ones on the page).

The earlier answers are read once into an index kept between page views
(`_index`, keyed on transfers.data_stamp(), so any change rebuilds it).
"""

import re
import unicodedata
from functools import lru_cache

from .models import Transaction

# Dates, times, card tails and long numbers change from one payment to the next.
# A masked account number ("To Acc No. : X607890") is kept: it says which
# account the money went to, and two accounts of one person differ only there.
_VOLATILE = re.compile(r"\b\d{1,2}[/.-]\d{1,2}([/.-]\d{2,4})?\b|\b\d{1,2}:\d{2}(:\d{2})?\b|(?<![x\d])\d{6,}")
HISTORY = 5000          # recent movements looked at for a match


def _plain(text):
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).lower()


@lru_cache(maxsize=100_000)
def text_key(bank_text):
    """The stable part of a bank text: 'Smoothie Corner 12/03/26 14:05' and
    'SMOOTHIE  CORNER 15/03/26 09:12' give the same key. Card tails ("Carta N.")
    are cut, short references like X9010 are kept (they name the shop)."""
    from .importing import short_description
    text = _VOLATILE.sub(" ", _plain(short_description(bank_text or "")))
    return _shop_only(re.sub(r"[^\w]+", " ", text).split())


def _shop_only(words):
    """K PLUS: "Paid for Ref X9002 Ksher_BC CAR WASH QR 11-22-3.V-AB_CD-100MF"
    and "Paid for Ref X9003 Ksher_BC CAR WASH QR" are the same shop: the Ref
    is the QR stand (a shop can have several) and what follows "QR" is the
    stand's code. Both are left out when the shop's name is there without
    them; "Paid for Ref X9010" alone keeps its Ref."""
    for i, w in enumerate(words[:-1]):
        if w == "ref" and re.fullmatch(r"x\d+", words[i + 1]):
            rest = words[:i + 1] + words[i + 2:]
            if names_payee(" ".join(words[i + 2:])):
                words = rest
            break
    if "qr" in words[1:]:
        # Only a stand code after it ("11 22 3 v ab_cd 100mf"): a word with
        # digits. Words without digits may be the shop's name: kept.
        at = words.index("qr", 1) + 1
        cut, tail = words[:at], words[at:]
        if tail and any(ch.isdigit() for w in tail for ch in w) and names_payee(" ".join(cut)):
            words = cut
    return " ".join(words)


# Words that say how the money moved, not to whom ("PMT. PROMPTPAY mPhone",
# "Transfer Withdrawal K PLUS To ..."). A bank text made only of them is the
# same for every payment, so it must not pass a category on to the next one.
_HOW = frozenset("""
    transfer trf withdrawal deposit payment pmt promptpay bill paid for goods to from
    of oth bk bank mphone ibank mobile internet k plus kplus edc shop myqr qr e wallet
    atm cash via enet online by ref no x acc account other own
    fr withd kasikornbank public com p email
    bonifico giroconto pagamento prelievo prelevamento addebito accredito
""".split())


def names_payee(key):
    """True when a text key says who was paid (a shop, a person, an account
    number), not only how: 'pmt promptpay mphone' -> False,
    'transfer withdrawal k plus to scb x9001 partner' -> True."""
    words = [w for w in (key or "").split() if w not in _HOW and not w.isdigit()]
    words = [w for w in words if not any(t in w for t in ("โอน", "ชำระ", "จ่าย"))]
    return bool(words)


def _compact(text):
    """Letters and digits only: 'McDonald's' -> 'mcdonalds'."""
    return re.sub(r"[\W_]+", "", _plain(text))


def from_bank_text(accounts, bank_text):
    """(category id, description) given last time to the same bank text on
    these accounts, newest first; (None, "") when never seen."""
    key = text_key(bank_text)
    if not names_payee(key):
        return None, ""
    rows = (Transaction.objects.filter(account__in=accounts)
            .exclude(bank_description="")
            .order_by("-date", "-id")
            .values_list("bank_description", "category_id", "description")[:HISTORY])
    for bank, cat_id, desc in rows:
        if text_key(bank) == key:
            from .importing import short_description
            # Only a description the user wrote: the bank's own text is not copied.
            mine = desc if desc and desc.strip() != short_description(bank).strip() else ""
            if cat_id or mine:
                return cat_id, mine
    return None, ""


def category_for(user, description):
    """The category of an earlier movement this user can see with the same
    description, or whose bank text starts with / contains it (at least 5
    letters, so "bar" does not match everything). None when nothing fits."""
    want = _compact(description)
    if len(want) < 3:
        return None
    qs = (Transaction.objects.visible_to(user).filter(category__isnull=False)
          .select_related("category"))
    exact = qs.filter(description__iexact=(description or "").strip()).order_by("-date", "-id")
    tx = exact.first()
    if tx:
        return tx.category
    rows = qs.order_by("-date", "-id").values_list("description", "bank_description",
                                                   "category_id")[:HISTORY]
    for desc, bank, cat_id in rows:
        if _compact(desc) == want:
            return _category(cat_id)
    if len(want) >= 5:
        for desc, bank, cat_id in rows:
            if want in _compact(bank) or want in _compact(desc):
                return _category(cat_id)
    return None


def _category(pk):
    from .models import Category
    return Category.objects.filter(pk=pk).first()


# ---------------------------------------------------------------------------
# "Like before": suggestions for movements already in the app (Review, Edit)
#
# A movement is "like" an earlier one when its bank text has the same stable
# part (text_key: dates, times and long numbers left out), or - for a typed
# entry without bank text - the same description. Only earlier movements
# that say something are used: a category, or a description the user wrote
# (not just the bank text copied). The same account counts first; other
# accounts the user can see only when the same account has nothing.
#
# Nothing is changed here: the pages show the choices, the user picks one.

from dataclasses import dataclass, field
from datetime import date as _date

MAX_EARLIER = 5         # earlier movements listed on the edit page
MAX_CHOICES = 3
MAX_ANSWERS = 3         # a bank text that was more things than this is "mixed": a warning


@dataclass
class Choice:
    """One answer earlier movements were given: a category and the
    description the user wrote ("" for none), how often, and when last."""
    category_id: int | None
    description: str
    count: int
    last: _date
    category: object = None             # Category, filled in by like_before()
    confirmed: int = 0                  # how many of `count` were checked (Review ✓)


@dataclass
class LikeBefore:
    """What `like_before` found for one movement: the answers (at most
    MAX_CHOICES, every one when `mixed`) and the earlier movements
    themselves (at most MAX_EARLIER)."""
    choices: list                       # Choice, most used first
    earlier: list = field(default_factory=list)   # (pk, date, amount, currency, description, category, confirmed)
    other_account: bool = False         # found only on other accounts
    total: int = 0                      # how many earlier ones there are in all (earlier: the newest)
    mixed: bool = False                 # more than MAX_ANSWERS answers: shown with a warning
    alike: int = 0                      # uncategorised ones like it (Review, "Use for all")

    @property
    def sure(self):
        """One answer only: every earlier movement agrees."""
        return len(self.choices) == 1 and not self.mixed


def _mine(description, bank_text):
    """The description the user wrote, or "" when it is only the bank text."""
    from .importing import short_description
    d = (description or "").strip()
    if not d or (bank_text and d == short_description(bank_text).strip()):
        return ""
    return d


def match_key(bank_text, description, payee=""):
    """What "the same movement" means for suggestions: "b:" + text_key of
    the bank text, or for a typed entry without one "d:" + its description
    (letters and digits only). "" when there is nothing to match on: a bank
    text that names no shop, or a description under 3 letters. A bank text
    that names no shop ("PMT. PROMPTPAY mPhone") with a payee from the bank's
    email (bank_emails.py): "p:" + the payee."""
    if bank_text and bank_text.strip():
        key = text_key(bank_text)
        if names_payee(key):
            return f"b:{key}"
        # "PMT. PROMPTPAY mPhone" is every payment: nothing to learn from it,
        # unless the email said who was paid.
        who = _compact(payee)
        return f"p:{who}" if len(who) >= 3 else ""
    want = _compact(description)
    return f"d:{want}" if len(want) >= 3 else ""


def _index(user):
    """{key: {account id: {"answers": {(category id, description): [count, last date, confirmed]},
    "earlier": [(pk, date, amount, currency, description, category id, confirmed)] newest first}}}
    over every movement this user can see that says something (a category or
    a description of their own). Kept 10 minutes while nothing changes
    (ledger/transfers.py, data_stamp)."""
    from django.core.cache import cache
    from .transfers import data_stamp
    cache_key = f"suggest:index8:{user.pk}:{data_stamp()}"
    index = cache.get(cache_key)
    if index is not None:
        return index
    index = {}
    rows = (Transaction.objects.visible_to(user)
            .order_by("-date", "-id")
            .values_list("pk", "account_id", "date", "amount", "account__currency",
                         "bank_description", "description", "category_id", "confirmed", "payee"))
    for pk, acct, d, amount, ccy, bank, desc, cat_id, checked, payee in rows.iterator():
        mine = _mine(desc, bank)
        if not (cat_id or mine):
            continue
        key = match_key(bank, desc, payee)
        if not key:
            continue
        here = index.setdefault(key, {}).setdefault(acct, {"answers": {}, "earlier": []})
        # A typed entry already has its description: only the category counts.
        answer = (cat_id, "" if key.startswith("d:") else mine)
        seen = here["answers"].setdefault(answer, [0, d, 0])
        seen[0] += 1                                    # rows come newest first: d stays the last
        seen[2] += bool(checked)
        if len(here["earlier"]) < MAX_EARLIER:
            here["earlier"].append((pk, d, amount, ccy, mine, cat_id, bool(checked)))
    cache.set(cache_key, index, 600)
    return index


def like_before(user, transactions):
    """{movement id: LikeBefore} for the given movements that have earlier
    ones like them (left out: none). A bank text that was more than
    MAX_ANSWERS things (e.g. "PMT. PROMPTPAY mPhone", or one description
    written in several ways) is `mixed`: every answer is listed, with a
    warning, and nothing takes it as sure (the AI is still asked)."""
    from .models import Category
    index = _index(user)
    result = {}
    for tx in transactions:
        by_account = index.get(match_key(tx.bank_description, tx.description, tx.payee))
        if not by_account:
            continue
        own = tx.account_id in by_account
        parts = [by_account[tx.account_id]] if own else list(by_account.values())
        answers, earlier = {}, []
        for part in parts:
            for answer, (count, last, checked) in part["answers"].items():
                got = answers.setdefault(answer, [0, last, 0])
                got[0] += count
                got[1] = max(got[1], last)
                got[2] += checked
            earlier += part["earlier"]
        # The movement itself is not "before" it (it is in the index when it
        # already has a category or a description of its own).
        key = match_key(tx.bank_description, tx.description, tx.payee)
        mine = _mine(tx.description, tx.bank_description)
        if own and (tx.category_id or mine):
            answer = (tx.category_id, "" if key.startswith("d:") else mine)
            if answer in answers:
                answers[answer][0] -= 1
                answers[answer][2] -= bool(tx.confirmed)
                if answers[answer][0] <= 0:
                    del answers[answer]
        earlier = sorted((e for e in earlier if e[0] != tx.pk), key=lambda e: e[1],
                         reverse=True)[:MAX_EARLIER]
        if not answers:
            continue
        mixed = len(answers) > MAX_ANSWERS
        choices = [Choice(cat_id, desc, count, last, confirmed=max(checked, 0))
                   for (cat_id, desc), (count, last, checked) in answers.items()]
        # With a category first (that is what is missing), then the one checked
        # most often (an import's guess may be wrong, a confirmed one was looked
        # at), then the most used, then the newest.
        choices.sort(key=lambda c: (c.category_id is None, -c.confirmed, -c.count,
                                    -c.last.toordinal()))
        result[tx.pk] = LikeBefore(choices=choices if mixed else choices[:MAX_CHOICES],
                                   earlier=earlier, other_account=not own,
                                   total=sum(c.count for c in choices), mixed=mixed)
    cats = Category.objects.select_related("parent").in_bulk(
        {c.category_id for lb in result.values() for c in lb.choices if c.category_id}
        | {e[5] for lb in result.values() for e in lb.earlier if e[5]})
    for lb in result.values():
        for c in lb.choices:
            c.category = cats.get(c.category_id)
        lb.earlier = [(pk, d, amount, ccy, mine, cats.get(cat_id), checked)
                      for pk, d, amount, ccy, mine, cat_id, checked in lb.earlier]
    return result


def all_earlier(user, tx, other_account=False):
    """Every movement like `tx` that like_before() learns from, newest
    first, not only the MAX_EARLIER newest: the edit page's "Show all".
    Same tuples as LikeBefore.earlier, with the Category filled in. Only
    `tx`'s account, unless like_before() found them on the other accounts."""
    from .models import Category
    key = match_key(tx.bank_description, tx.description, tx.payee)
    if not key:
        return []
    rows = Transaction.objects.visible_to(user).exclude(pk=tx.pk).order_by("-date", "-id")
    if not other_account:
        rows = rows.filter(account_id=tx.account_id)
    rows = rows.filter(bank_description="") if key.startswith("d:") else rows.exclude(bank_description="")
    found = []
    for pk, d, amount, ccy, bank, desc, cat_id, checked, payee in rows.values_list(
            "pk", "date", "amount", "account__currency", "bank_description", "description",
            "category_id", "confirmed", "payee").iterator():
        mine = _mine(desc, bank)
        if (cat_id or mine) and match_key(bank, desc, payee) == key:
            found.append((pk, d, amount, ccy, mine, cat_id, bool(checked)))
    cats = Category.objects.select_related("parent").in_bulk({e[5] for e in found if e[5]})
    return [(pk, d, amount, ccy, mine, cats.get(cat_id), checked)
            for pk, d, amount, ccy, mine, cat_id, checked in found]


def alike_to_check(tx):
    """The other movements of the same account, not confirmed yet, with the
    same bank text (or, typed ones, the same description): what "Apply to
    the others too" on the edit page changes. Confirmed ones were checked by
    hand and are left alone."""
    return _same_key(tx, Transaction.objects.filter(confirmed=False))


def all_alike(tx):
    """The other movements of the same account with the same bank text (or,
    typed ones, the same description), confirmed ones too: what "Make them
    all the same" on the edit page changes."""
    return _same_key(tx, Transaction.objects.all())


def _same_key(tx, rows):
    key = match_key(tx.bank_description, tx.description, tx.payee)
    if not key:
        return []
    rows = rows.filter(account_id=tx.account_id).exclude(pk=tx.pk).order_by("-date", "-id")
    if key.startswith("d:"):
        rows = rows.filter(bank_description="")
    else:
        rows = rows.exclude(bank_description="")
    return [t for t in rows.iterator() if match_key(t.bank_description, t.description, t.payee) == key]


def apply_to_alike(tx, others):
    """Give `others` the category of `tx` (none too: a category removed is
    removed from them as well), and its description when it is one the user
    wrote, only where they have none of their own (a description typed by
    hand is never replaced). Returns how many changed."""
    mine = _mine(tx.description, tx.bank_description)
    n = 0
    for t in others:
        fields = []
        if t.category_id != tx.category_id:
            t.category_id = tx.category_id
            fields.append("category")
        if mine and t.description != mine and not _mine(t.description, t.bank_description):
            t.description = mine
            fields.append("description")
        if fields:
            t.save(update_fields=fields)        # one by one: signals keep caches right
            n += 1
    return n


def unify(tx, others, confirm=None):
    """Make `others` like `tx`: the same description (the one the user wrote;
    when `tx` has none, each keeps only its own bank text), category and who
    spent it, and, when `confirm` is True or False (the admin's tick), the
    same Confirmed. Tags, notes, dates and amounts are left alone. Returns
    how many changed."""
    from django.utils import timezone

    from .importing import short_description
    mine = _mine(tx.description, tx.bank_description)
    n = 0
    for t in others:
        want = {"category_id": tx.category_id, "spent_by_id": tx.spent_by_id,
                "shared_expense": tx.shared_expense}
        if mine or not t.bank_description:
            want["description"] = mine or tx.description
        elif _mine(t.description, t.bank_description):
            want["description"] = short_description(t.bank_description)
        if confirm is not None:
            want["confirmed"] = confirm
        fields = [f for f, v in want.items() if getattr(t, f) != v]
        if not fields:
            continue
        for f in fields:
            setattr(t, f, want[f])
        if "confirmed" in fields:
            t.confirmed_at = timezone.now() if confirm else None
            fields.append("confirmed_at")
        t.save(update_fields=[f.removesuffix("_id") for f in fields])   # signals keep caches right
        n += 1
    return n


def apply_choice(tx, choice):
    """Give `tx` the choice's category and description. The description is
    only replaced when the movement has none of its own (empty, or just the
    bank text); a category already set is replaced. Returns True if changed."""
    changed = []
    if choice.category_id and tx.category_id != choice.category_id:
        tx.category_id = choice.category_id
        changed.append("category")
    if choice.description and not _mine(tx.description, tx.bank_description) \
            and tx.description != choice.description:
        tx.description = choice.description
        changed.append("description")
    if changed:
        tx.save(update_fields=changed)
    return bool(changed)
