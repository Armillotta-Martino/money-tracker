"""Check a bank document against the app, without changing anything.

The file is read with the same parsers as Import. Each line of the file is
paired with a movement of the same account: first the movement imported
from that very line (same fingerprint), then one with the same amount a few
days apart, then one on about the same day with the same sign but another
amount. What is left over is missing in the app (lines of the file) or only
in the app (movements in the file's period that the file does not have).
Statements with balances are also compared with the app's balance."""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from django.core.files import File
from django.utils import timezone

from .importers import PARSERS, ParseError, PasswordRequired, detect_format
from .importing import MATCH_DAYS, fingerprints, normalize_ref
from .models import Account, Transaction


@dataclass
class Result:
    ok: bool = False                 # the file could be read
    reason: str = ""                 # why not, when it could not
    parser: str = ""
    start: object = None
    end: object = None
    lines: int = 0
    matched: int = 0
    matched_ids: list = field(default_factory=list)    # app movements the file proves
    matched_state: dict = field(default_factory=dict)   # id -> "date|amount" when checked
    missing: list = field(default_factory=list)        # file lines not in the app
    extra: list = field(default_factory=list)          # app movements not in the file
    different: list = field(default_factory=list)      # (line, movement): same day, other amount
    moved: int = 0                                     # matched with another date
    other_account: str = ""        # the IBAN in the file is not this account's
    other_account_name: str = ""   # ... and it is this other account's
    opening: tuple | None = None   # (file, app) balances, when the file has them
    closing: tuple | None = None
    notes: list = field(default_factory=list)

    @property
    def all_good(self):
        return (self.ok and not self.missing and not self.extra and not self.different
                and not self.other_account
                and (self.opening is None or self.opening[0] == self.opening[1])
                and (self.closing is None or self.closing[0] == self.closing[1]))

    def summary(self):
        """Saved on the document: the badge in the list, and on Review which
        movement is in the file (matched), differs, or is not in it (extra)."""
        now = timezone.now().isoformat()
        if not self.ok:
            return {"ok": False, "reason": self.reason, "at": now}
        money = lambda v: None if v is None else str(v)  # noqa: E731
        return {
            "ok": True, "good": self.all_good, "at": now,
            "start": self.start.isoformat(), "end": self.end.isoformat(),
            "lines": self.lines, "moved": self.moved,
            "matched_ids": self.matched_ids, "matched_state": self.matched_state,
            "different": [{"id": t.pk, "amount": str(l.amount), "date": l.date.isoformat()}
                          for l, t in self.different],
            "extra_ids": [t.pk for t in self.extra],
            "missing_lines": [{"date": l.date.isoformat(), "amount": str(l.amount),
                               "description": l.description[:120]} for l in self.missing[:500]],
            "missing": len(self.missing), "extra": len(self.extra),
            "other_account": self.other_account, "other_account_name": self.other_account_name,
            "opening": [money(v) for v in self.opening] if self.opening else None,
            "closing": [money(v) for v in self.closing] if self.closing else None,
            "notes": self.notes,
        }


def state_of(t):
    """What the check saw of a movement: confirming later needs it unchanged."""
    return f"{t.date.isoformat()}|{t.amount.normalize()}"


def row_ids(check):
    """The app movements reviewed with a document: found in the file, with
    another amount, or in its period but not in the file."""
    if not check.get("ok") or "matched_ids" not in check:
        return []
    return check["matched_ids"] + [d["id"] for d in check["different"]] + check["extra_ids"]


def read(doc, password=None):
    """(parser key, ParsedStatement) or raises ParseError. `password` opens a
    protected PDF; it is used in memory only."""
    # Straight from the storage: the model's file can be opened only once.
    with doc.file.storage.open(doc.file.name, "rb") as fh:
        f = File(fh, name=doc.filename)
        key = detect_format(f, password)
        f.seek(0)
        return key, PARSERS[key](f, password=password)


def check(doc, user, password=None):
    res = Result()
    try:
        res.parser, st = read(doc, password)
    except PasswordRequired:
        res.reason = "password"
        return res
    except (ParseError, KeyError):
        res.reason = "format"
        return res
    except OSError:
        res.reason = "missing"
        return res
    if not st.lines:
        res.reason = "empty"
        return res
    res.ok = True
    res.notes = st.notes
    account = doc.account

    ref = normalize_ref(st.account_ref)
    if ref and account.refs() and not account.matches_ref(ref):
        res.other_account = st.account_ref
        owner = next((a for a in Account.objects.visible_to(user) if a.matches_ref(ref)), None)
        res.other_account_name = owner.name if owner else ""

    if st.opening_balance is not None and st.period_start and st.period_end:
        res.start, res.end = st.period_start, st.period_end      # a statement: its own period
    else:
        # A movements list (Hype) is cut by operation date: a payment of 31
        # December booked on 2 January belongs to that year's file.
        when = [l.value_date or l.date for l in st.lines]
        res.start, res.end = min(when), max(when)
    res.lines = len(st.lines)
    # A movement may be in the app with the booking date or with the operation
    # date (value_date), which for card payments can be a week earlier.
    gap = max((abs((l.date - l.value_date).days) for l in st.lines if l.value_date), default=0)
    pad = timedelta(days=MATCH_DAYS + gap)
    pool = list(Transaction.objects.filter(account=account, date__gte=res.start - pad,
                                           date__lte=res.end + pad)
                .select_related("category", "category__parent").order_by("date", "id"))
    free = {t.pk: t for t in pool}
    by_fp = {t.fingerprint: t for t in pool if t.fingerprint}

    def days(line, t):
        d = abs((t.date - line.date).days)
        if line.value_date:
            d = min(d, abs((t.date - line.value_date).days))
        return d

    left = []
    for line, fp in zip(st.lines, fingerprints(st.lines)):
        t = by_fp.get(fp)
        if t is not None and t.pk in free:
            del free[t.pk]
            res.matched += 1
            res.matched_ids.append(t.pk)
            res.matched_state[str(t.pk)] = state_of(t)
        else:
            left.append(line)

    def rank(line, t):
        # nearest first; on a tie the one inside the period, then the one on
        # the booking date (so a line does not take the next statement's movement)
        return (days(line, t), not res.start <= t.date <= res.end, abs((t.date - line.date).days))

    def closest(line, ok, within):
        best = None
        for t in free.values():
            if days(line, t) <= within and ok(t) and (best is None or rank(line, t) < rank(line, best)):
                best = t
        return best

    still = []
    for line in left:                                     # same amount, a few days apart
        t = closest(line, lambda t, a=line.amount: t.amount == a, MATCH_DAYS)
        if t is None:
            still.append(line)
            continue
        del free[t.pk]
        res.matched += 1
        res.matched_ids.append(t.pk)
        res.matched_state[str(t.pk)] = state_of(t)
        res.moved += t.date not in (line.date, line.value_date)

    for line in still:                                    # about the same day, other amount
        t = None
        if abs(line.amount) > 0:
            t = closest(line, lambda t, a=line.amount: (t.amount < 0) == (a < 0)
                        and abs(t.amount - a) <= abs(a) * Decimal("0.2"), 1)
        if t is None:
            res.missing.append(line)
        else:
            del free[t.pk]
            res.different.append((line, t))

    res.extra = [t for t in free.values() if res.start <= t.date <= res.end]

    if st.opening_balance is not None:
        res.opening = (st.opening_balance, account.balance(res.start - timedelta(days=1)))
    if st.closing_balance is not None:
        res.closing = (st.closing_balance, account.balance(res.end))
    return res


def check_and_save(doc, user, password=None):
    """Check and keep the result on the document (never the password)."""
    res = check(doc, user, password)
    doc.check_result = res.summary()
    if password and (res.ok or res.reason != "password"):
        doc.check_result["protected"] = True     # Import of its missing lines asks it again
    doc.save(update_fields=["check_result"])
    return res

