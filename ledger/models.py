"""Data model.

People: Profile (language, currencies, default account, pages hidden by the
admin). Money: Account (owner + visibility: shared / personal / hidden),
Category (general › specific; movements take a specific one), Transaction
(signed amounts: negative = money out; spent_by / shared_expense = whose it is), FxRate, Currency. Imports: ImportBatch,
ImportLine, Rule. Investments: Instrument, Trade, Split, Price, TaxRate,
CapitalGainEntry, FeeRule, OvernightRule, ReferenceRate. Others: Asset,
FireSettings, WidgetKey, SiteSettings, TextTranslation.

Visibility is enforced here, in the querysets (visible_to / usable_by), so
every page gets only what the user may see.
"""

import re
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _

MONEY = {"max_digits": 14, "decimal_places": 2}
# Amounts in another currency can be crypto: 0.12345 ETH.
ORIGINAL = {"max_digits": 20, "decimal_places": 8}


class Profile(models.Model):
    """Per-user preferences."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    # Choices come from settings.LANGUAGES at run time (ProfileForm), because
    # the admin can add languages.
    language = models.CharField(_("language"), max_length=8, default="en")
    display_currency = models.CharField(_("display currency"), max_length=3, default="EUR")
    default_account = models.ForeignKey("Account", null=True, blank=True,
                                        on_delete=models.SET_NULL,
                                        verbose_name=_("default account"))
    # Pages the admin switched off for this user (keys of ledger.access.PAGES).
    hidden_pages = models.JSONField(default=list, blank=True)
    # Rows per page chosen on the long lists, e.g. {"transactions": 50}.
    page_sizes = models.JSONField(default=dict, blank=True)
    # Columns chosen per table, e.g. {"review": {"who": true}} (columns.py).
    columns = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"Profile of {self.user}"


class NetWorthGoal(models.Model):
    """The net worth a user wants to reach (Net worth page, ledger/goal.py)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="net_worth_goal")
    # Typed, or worked out from `spend`: spend x 12 / withdrawal.
    amount = models.DecimalField(_("amount"), **MONEY)
    currency = models.CharField(_("currency"), max_length=3)
    spend = models.DecimalField(_("spending a month to cover"), null=True, blank=True, **MONEY)
    # Empty = as on the FIRE page (scenario 1, savings of the year). The return
    # and the inflation are always those of the FIRE page (FireSettings).
    withdrawal = models.DecimalField(_("withdrawal rate"), max_digits=5, decimal_places=2,
                                     null=True, blank=True)
    saving = models.DecimalField(_("savings a month"), null=True, blank=True, **MONEY)
    # The last day of the month chosen; empty = no hurry.
    by = models.DateField(_("reach it by"), null=True, blank=True)

    def __str__(self):
        return f"{self.amount} {self.currency}"


class FireSettings(models.Model):
    """The FIRE simulator settings of a user (ledger/fire.py), with the keys of
    fire_settings.json: trading returns, savings per year, four scenarios."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="fire")
    simulator = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"FIRE settings of {self.user}"


class AccountQuerySet(models.QuerySet):
    def visible_to(self, user):
        """Accounts the user may see: shared ones, their own, and other
        people's personal accounts (read-only). Hidden accounts of other
        users are never returned."""
        return self.filter(
            Q(visibility=Account.SHARED)
            | Q(owner=user)
            | Q(visibility=Account.PERSONAL)
        )

    def usable_by(self, user):
        """Accounts the user may add transactions to."""
        return self.filter(Q(visibility=Account.SHARED) | Q(owner=user))


class Account(models.Model):
    SHARED = "shared"
    PERSONAL = "personal"
    HIDDEN = "hidden"
    VISIBILITY_CHOICES = [
        (SHARED, _("Shared: both can see and use")),
        (PERSONAL, _("Personal: the other user sees it read-only")),
        (HIDDEN, _("Hidden: only the owner knows it exists")),
    ]

    BANK = "bank"
    CASH = "cash"
    BROKER = "broker"
    CRYPTO = "crypto"
    EWALLET = "ewallet"
    TYPE_CHOICES = [
        (BANK, _("Bank")),
        (CASH, _("Cash")),
        (BROKER, _("Broker")),
        (CRYPTO, _("Crypto")),
        (EWALLET, _("E-wallet")),
    ]

    name = models.CharField(_("name"), max_length=80)
    kind = models.CharField(_("type"), max_length=10, choices=TYPE_CHOICES, default=BANK)
    currency = models.CharField(_("currency"), max_length=3)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name="accounts", verbose_name=_("owner"))
    visibility = models.CharField(_("visibility"), max_length=10,
                                  choices=VISIBILITY_CHOICES, default=PERSONAL)
    opening_balance = models.DecimalField(_("opening balance"), default=Decimal("0"), **MONEY)
    opening_date = models.DateField(_("opening date"), default=timezone.localdate)
    is_active = models.BooleanField(_("active"), default=True)
    # How often a statement of this account is imported: the monthly
    # checklist lists the ones still missing (checklist.py). Empty = never.
    MONTH, QUARTER, YEAR = "month", "quarter", "year"
    STATEMENT_CHOICES = [("", _("Not in the checklist")), (MONTH, _("Every month")),
                         (QUARTER, _("Every quarter")), (YEAR, _("Every year"))]
    statement_every = models.CharField(
        _("statement to import"), max_length=8, choices=STATEMENT_CHOICES, blank=True,
        default="", help_text=_("The monthly checklist reminds you when it is missing."))
    # IBAN or account number without spaces. When set, statements for another
    # account are refused on import.
    bank_ref = models.CharField(_("IBAN / account number"), max_length=40, blank=True)
    # Earlier IBANs of the same account (a bank that changed it): old files
    # carry them and still belong here.
    old_refs = models.CharField(
        _("previous IBANs"), max_length=200, blank=True,
        help_text=_("If the bank changed the IBAN: the old ones, separated by commas. "
                    "Files with an old IBAN are then recognised as this account."))
    # Look of the account on the overview.
    logo = models.ImageField(_("logo"), upload_to="logos/", blank=True)
    color = models.CharField(_("colour"), max_length=7, blank=True,
                             help_text=_("For the icon background, e.g. #1a5fb4."))
    sort_order = models.PositiveIntegerField(_("order"), default=100,
                                             help_text=_("Lower numbers come first."))
    show_on_overview = models.BooleanField(
        _("show on the overview"), default=True,
        help_text=_("When off, the account is not listed on the overview "
                    "(it still counts in the totals)."))

    objects = AccountQuerySet.as_manager()

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return f"{self.name} ({self.currency})"

    def matches_ref(self, ref):
        """The IBAN / account number of a file is this account's: one of its
        IBANs, or the account number at the end of one (Fineco's Excel
        writes 1234567, the IBAN ends in …000001234567)."""
        from .importing import normalize_ref
        ref = normalize_ref(ref)
        if not ref:
            return False
        refs = self.refs()
        if re.fullmatch(r"X+\d{4,}", ref):   # masked (old KBank: XXXXXX7890): same length, same end
            tail = ref.lstrip("X")
            return any(len(r) == len(ref) and r.endswith(tail) for r in refs)
        return ref in refs or (ref.isdigit() and len(ref) >= 6
                               and any(r.endswith(ref) for r in refs))

    def refs(self):
        """The current and previous IBANs / account numbers, normalised."""
        from .importing import normalize_ref
        return {r for r in (normalize_ref(x) for x in [self.bank_ref, *self.old_refs.split(",")]) if r}

    @property
    def visibility_short(self):
        return {self.SHARED: _("Shared"), self.PERSONAL: _("Personal"),
                self.HIDDEN: _("Hidden")}[self.visibility]

    def balance(self, on_date=None):
        """Balance in the account's own currency at the end of `on_date`."""
        txs = self.transactions.all()
        if on_date is not None:
            txs = txs.filter(date__lte=on_date)
        total = txs.aggregate(s=Sum("amount"))["s"] or Decimal("0")
        # SQLite sums decimals as floats: round back to cents.
        return (self.opening_balance + total).quantize(self.quantum)

    @property
    def quantum(self):
        """Smallest unit of the balance: cents, or 8 decimals for crypto."""
        return Decimal("0.00000001") if self.kind == self.CRYPTO else Decimal("0.01")


class CategoryQuerySet(models.QuerySet):
    def specific(self):
        """The categories a movement can have: the specific ones (with a general
        category above them). The general one follows from the specific one."""
        return self.filter(parent__isnull=False).select_related("parent")


class Category(models.Model):
    """Primary (general) / Secondary (specific) category, with a name in each
    app language. Movements always get a specific one."""

    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                               related_name="children", verbose_name=_("primary category"))
    name_en = models.CharField(_("name (English)"), max_length=80)
    name_it = models.CharField(_("name (Italian)"), max_length=80, blank=True)
    name_th = models.CharField(_("name (Thai)"), max_length=80, blank=True)
    icon = models.CharField(_("icon"), max_length=8, blank=True,
                            help_text=_("An emoji shown next to the category, e.g. 🍜"))
    counts_as_spending = models.BooleanField(_("counts as spending"), default=True)
    is_internal_transfer = models.BooleanField(_("internal transfer"), default=False)
    is_trading = models.BooleanField(_("trading"), default=False)
    is_asset_purchase = models.BooleanField(_("asset purchase"), default=False)
    # Names in languages added later by the admin: {"de": "Essen", ...}
    names = models.JSONField(default=dict, blank=True)

    objects = CategoryQuerySet.as_manager()

    class Meta:
        ordering = ["parent__name_en", "name_en"]
        verbose_name_plural = _("categories")

    @property
    def name(self):
        """Name in the active language, falling back to English."""
        lang = (get_language() or "en")[:2]
        return ((self.names or {}).get(lang) or getattr(self, f"name_{lang}", "")
                or self.name_en)

    @property
    def display_icon(self):
        """The category's emoji, or its primary category's."""
        return self.icon or (self.parent.icon if self.parent else "") or "•"

    def __str__(self):
        return f"{self.parent.name} › {self.name}" if self.parent else self.name


class Tag(models.Model):
    """A free label for movements across categories: a trip (Australia), a
    country (Thailand), a project. One movement can have several. Shared by
    everybody; see tags.py."""

    name = models.CharField(_("name"), max_length=40)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(Lower("name"),
                                               name="tag_name_unique_ignoring_case")]

    def __str__(self):
        return self.name


class TransactionQuerySet(models.QuerySet):
    def visible_to(self, user):
        return self.filter(account__in=Account.objects.visible_to(user))


class Transaction(models.Model):
    account = models.ForeignKey(Account, on_delete=models.PROTECT,
                                related_name="transactions", verbose_name=_("account"))
    date = models.DateField(_("date"), default=timezone.localdate)
    # The time of day, when known (Thai statements print it, or typed on the
    # edit page): only to remember what it was; shown on Review.
    time = models.TimeField(_("time"), null=True, blank=True)
    # Signed amount in the account's currency: negative = money out.
    amount = models.DecimalField(_("amount"), **ORIGINAL)    # crypto accounts: 0.12345 ETH
    # What was paid at the shop, e.g. 500 THB paid with a EUR card.
    original_amount = models.DecimalField(_("original amount"), **ORIGINAL)
    original_currency = models.CharField(_("original currency"), max_length=3)
    # True while `amount` is a market-rate estimate and not the bank's real figure.
    amount_is_estimated = models.BooleanField(_("estimated"), default=False)
    description = models.CharField(_("description"), max_length=255, blank=True)
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL,
                                 verbose_name=_("category"))
    note = models.TextField(_("note"), blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    # Sent by the phone, so an offline entry sent twice is stored only once.
    client_uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    # Filled when the transaction comes from (or was confirmed by) a bank statement.
    value_date = models.DateField(_("value date"), null=True, blank=True)
    bank_description = models.CharField(_("bank description"), max_length=500, blank=True)
    # Who was paid (or who paid), from the bank's notification email when the
    # statement does not say ("PMT. PROMPTPAY mPhone"): ledger/bank_emails.py.
    payee = models.CharField(_("payee"), max_length=200, blank=True)
    import_batch = models.ForeignKey("ImportBatch", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="transactions")
    # Identifies a statement line, so overlapping statements never import it twice.
    fingerprint = models.CharField(max_length=200, blank=True, db_index=True)
    # Where an entry came from when it was not typed in the app nor imported
    # from a statement, e.g. "sheets:2024:Mar:12" for the Google Sheets history.
    # Re-running that import skips entries already there.
    source = models.CharField(max_length=120, blank=True, db_index=True)
    # Ticked by the admin on the review page after checking the row against
    # a separate Excel. Only a mark: the row can still be edited.
    confirmed = models.BooleanField(_("confirmed"), default=False, db_index=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    # The other leg of a transfer between own accounts (set on both legs).
    transfer_peer = models.OneToOneField("self", null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name="+",
                                         verbose_name=_("other side of the transfer"))

    # Who spent (or received) it. Empty = the owner of the account; it can be
    # set to the other person (paid with the other's card) or to "shared".
    spent_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="+",
                                 verbose_name=_("spent by"))
    shared_expense = models.BooleanField(_("shared"), default=False)
    tags = models.ManyToManyField(Tag, blank=True, related_name="transactions",
                                  verbose_name=_("tags"))

    objects = TransactionQuerySet.as_manager()

    class Meta:
        ordering = ["-date", "-id"]

    @property
    def spender(self):
        """The person this movement belongs to, or None when it is shared."""
        if self.shared_expense:
            return None
        return self.spent_by or self.account.owner

    @property
    def is_transfer(self):
        """Money moved between own accounts: never income or spending."""
        cat = self.category
        return bool(self.transfer_peer_id) or (cat is not None and (
            cat.is_internal_transfer or (cat.parent is not None
                                         and cat.parent.is_internal_transfer)))

    def __str__(self):
        return f"{self.date} {self.account.name} {self.amount}"


class TransferDismissal(models.Model):
    """A suggested transfer pair the user said is not a transfer."""

    out_tx = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name="+")
    in_tx = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name="+")
    dismissed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                     related_name="+")
    dismissed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("out_tx", "in_tx")]


class Rule(models.Model):
    """If the bank description contains `pattern` (any upper/lower case),
    suggest `category`. Lower priority numbers are checked first."""

    pattern = models.CharField(_("text contains"), max_length=120)
    category = models.ForeignKey(Category, on_delete=models.CASCADE, verbose_name=_("category"))
    account = models.ForeignKey(Account, null=True, blank=True, on_delete=models.CASCADE,
                                verbose_name=_("only for account"))
    priority = models.PositiveIntegerField(_("priority"), default=100)

    class Meta:
        ordering = ["priority", "id"]

    def __str__(self):
        return f"“{self.pattern}” → {self.category}"


class ImportBatch(models.Model):
    """One uploaded bank statement."""

    PREVIEW = "preview"
    CONFIRMED = "confirmed"
    STATUS_CHOICES = [(PREVIEW, _("Preview")), (CONFIRMED, _("Confirmed"))]

    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="imports",
                                verbose_name=_("account"))
    parser = models.CharField(max_length=30)
    file = models.FileField(upload_to="imports/%Y/")
    filename = models.CharField(max_length=255)
    file_sha256 = models.CharField(max_length=64, db_index=True)
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    opening_balance = models.DecimalField(null=True, blank=True, **MONEY)
    closing_balance = models.DecimalField(null=True, blank=True, **MONEY)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=PREVIEW)
    # Messages from the parser, e.g. pending movements that were skipped.
    notes = models.TextField(blank=True)
    # IBAN / account number printed on the statement.
    account_ref = models.CharField(max_length=40, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.account.name} {self.period_start}..{self.period_end} ({self.status})"


class ImportLine(models.Model):
    NEW = "new"
    MATCH = "match"
    DUPLICATE = "duplicate"
    ACTION_CHOICES = [
        (NEW, _("New")),
        (MATCH, _("Matches an entry added by hand")),
        (DUPLICATE, _("Already imported")),
    ]

    batch = models.ForeignKey(ImportBatch, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveIntegerField()
    date = models.DateField()
    time = models.TimeField(null=True, blank=True)
    value_date = models.DateField(null=True, blank=True)
    amount = models.DecimalField(**MONEY)
    description = models.CharField(max_length=500)
    original_amount = models.DecimalField(null=True, blank=True, **ORIGINAL)
    original_currency = models.CharField(max_length=3, blank=True)
    fingerprint = models.CharField(max_length=200)
    action = models.CharField(max_length=10, choices=ACTION_CHOICES)
    matched = models.ForeignKey(Transaction, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="+")
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL)
    # The description given last time to the same bank text ("Smoothie at Corner").
    suggested_description = models.CharField(max_length=255, blank=True)
    # Imported already: the rows can be imported a few at a time, the rest
    # waits in the preview.
    done = models.BooleanField(default=False)

    class Meta:
        ordering = ["position"]

    @property
    def waiting(self):
        """Still to import (not imported, not already in the app)."""
        return not self.done and self.action != self.DUPLICATE


class FxRate(models.Model):
    """1 unit of `base` = `rate` units of `quote`, on `date`."""

    date = models.DateField()
    base = models.CharField(max_length=3)
    quote = models.CharField(max_length=3)
    rate = models.DecimalField(max_digits=18, decimal_places=8)

    class Meta:
        unique_together = [("date", "base", "quote")]
        ordering = ["-date"]

    def __str__(self):
        return f"{self.date} 1 {self.base} = {self.rate} {self.quote}"


# ---------------------------------------------------------------------------
# Investments, depreciating assets and capital gain tax (net worth)

class Instrument(models.Model):
    """Something with a market price: a CFD, a future, a stock/ETF, a crypto."""

    CFD = "cfd"
    FUTURE = "future"
    STOCK = "stock"
    CRYPTO = "crypto"
    KIND_CHOICES = [(CFD, "CFD"), (FUTURE, _("Future")), (STOCK, _("Stock / ETF")),
                    (CRYPTO, _("Crypto"))]
    LEVERAGED = {CFD, FUTURE}
    # What the CFD / future is on: brokers price overnight financing by this.
    SHARE, INDEX, FOREX, COMMODITY, BOND = "share", "index", "forex", "commodity", "bond"
    ASSET_CLASS_CHOICES = [(SHARE, _("Share")), (INDEX, _("Index")), (FOREX, _("Forex")),
                           (COMMODITY, _("Commodity")), (BOND, _("Bond"))]

    name = models.CharField(_("name"), max_length=80, unique=True)
    symbol = models.CharField(_("symbol"), max_length=20, blank=True)
    kind = models.CharField(_("type"), max_length=10, choices=KIND_CHOICES, default=CFD)
    # Currency of the price (EUR for ETH quoted in EUR).
    currency = models.CharField(_("price currency"), max_length=3, default="USD")
    # Value of 1 lot = price x multiplier (e.g. 0.01 for some futures).
    multiplier = models.DecimalField(_("multiplier"), max_digits=12, decimal_places=6,
                                     default=Decimal("1"))
    default_margin = models.DecimalField(_("default margin %"), max_digits=6, decimal_places=2,
                                         null=True, blank=True)
    asset_class = models.CharField(_("instrument type"), max_length=10,
                                   choices=ASSET_CLASS_CHOICES, default=SHARE)
    # Symbol for the price download (Yahoo Finance), e.g. NFLX, ^GSPC, ETH-EUR.
    price_symbol = models.CharField(_("price symbol"), max_length=30, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def is_leveraged(self):
        """CFDs and futures: worth margin + profit/loss, not lots x price."""
        return self.kind in self.LEVERAGED


class Trade(models.Model):
    BUY = "buy"
    SELL = "sell"
    SIDE_CHOICES = [(BUY, _("Buy")), (SELL, _("Sell"))]

    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="trades",
                                verbose_name=_("account"))
    instrument = models.ForeignKey(Instrument, on_delete=models.PROTECT, related_name="trades",
                                   verbose_name=_("instrument"))
    date = models.DateField(_("date"))
    value_date = models.DateField(_("value date"), null=True, blank=True)
    side = models.CharField(_("side"), max_length=4, choices=SIDE_CHOICES)
    quantity = models.DecimalField(_("quantity"), max_digits=18, decimal_places=8)
    price = models.DecimalField(_("price"), max_digits=18, decimal_places=6)
    # Units of the instrument currency for 1 EUR on that day (Fineco "Cambio").
    fx_rate = models.DecimalField(_("exchange rate"), max_digits=14, decimal_places=6,
                                  default=Decimal("1"))
    # Fineco "Controvalore" in EUR (includes the contract multiplier).
    counter_value_eur = models.DecimalField(_("counter value (EUR)"), **MONEY)
    margin_pct = models.DecimalField(_("margin %"), max_digits=6, decimal_places=2,
                                     null=True, blank=True)
    # An opening trade stays open until `closed_on`. `paired` = it has been
    # matched with the opposite trade(s); a closing trade is paired and has no
    # closed_on, so it is never open.
    closed_on = models.DateField(_("closed on"), null=True, blank=True)
    paired = models.BooleanField(_("paired"), default=False)
    note = models.CharField(_("note"), max_length=200, blank=True)
    source = models.CharField(max_length=120, blank=True, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name="+", null=True, blank=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return f"{self.date} {self.get_side_display()} {self.quantity} {self.instrument}"

    @property
    def sign(self):
        return 1 if self.side == self.BUY else -1

    @property
    def cost_in_currency(self):
        """Counter value in the instrument currency, signed (sell = negative)."""
        return self.sign * self.counter_value_eur * self.fx_rate

    @property
    def margin_eur(self):
        if not self.margin_pct:
            return Decimal("0")
        return self.quantity * self.price / self.fx_rate * self.margin_pct / 100

    def is_open(self, on_date):
        if self.date > on_date or not self.quantity:
            return False
        return not self.paired or (self.closed_on is not None and self.closed_on > on_date)


class Split(models.Model):
    instrument = models.ForeignKey(Instrument, on_delete=models.CASCADE, related_name="splits")
    date = models.DateField(_("date"))
    ratio = models.DecimalField(_("ratio"), max_digits=10, decimal_places=4,
                                help_text=_("New shares for 1 old share, e.g. 10"))

    class Meta:
        unique_together = [("instrument", "date")]
        ordering = ["date"]


class Price(models.Model):
    """Closing price as traded on that day (not adjusted for later splits)."""

    instrument = models.ForeignKey(Instrument, on_delete=models.CASCADE, related_name="prices")
    date = models.DateField()
    close = models.DecimalField(max_digits=18, decimal_places=6)

    class Meta:
        unique_together = [("instrument", "date")]
        ordering = ["-date"]


class TaxRate(models.Model):
    """Capital gain tax rate, valid from a date (e.g. 26% in Italy)."""

    valid_from = models.DateField(_("valid from"))
    country = models.CharField(_("country"), max_length=40)
    rate = models.DecimalField(_("rate %"), max_digits=5, decimal_places=2)

    class Meta:
        ordering = ["-valid_from"]

    def __str__(self):
        return f"{self.country} {self.rate}% from {self.valid_from}"


class CapitalGainEntry(models.Model):
    """One line of the broker's capital gain report (Fineco "zainetto fiscale")."""

    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="capital_gains")
    date = models.DateField(_("date"))
    taxable = models.DecimalField(_("taxable"), **MONEY)
    losses_used = models.DecimalField(_("losses used"), **MONEY)
    tax = models.DecimalField(_("tax"), **MONEY)
    losses_left = models.DecimalField(_("losses still to use"), **MONEY)
    source = models.CharField(max_length=120, blank=True, db_index=True)

    class Meta:
        ordering = ["date", "id"]


class Asset(models.Model):
    """Something owned that loses value every year (car, laptop, drone...)."""

    name = models.CharField(_("name"), max_length=100)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name="assets", verbose_name=_("owner"))
    visibility = models.CharField(_("visibility"), max_length=10,
                                  choices=Account.VISIBILITY_CHOICES, default=Account.PERSONAL)
    purchase_date = models.DateField(_("purchase date"))
    price = models.DecimalField(_("purchase price"), **MONEY)
    currency = models.CharField(_("currency"), max_length=3, default="EUR")
    first_year_rate = models.DecimalField(_("first year depreciation %"), max_digits=5,
                                          decimal_places=2)
    yearly_rate = models.DecimalField(_("yearly depreciation %"), max_digits=5,
                                      decimal_places=2)
    sold_on = models.DateField(_("sold / gone on"), null=True, blank=True)
    note = models.CharField(_("note"), max_length=200, blank=True)

    objects = AccountQuerySet.as_manager()   # same visibility rules as accounts

    class Meta:
        ordering = ["purchase_date", "name"]

    def __str__(self):
        return self.name

    def value(self, on_date):
        """Full price from the purchase month; on each 1 January it loses the
        first-year rate (the first time) or the yearly rate (afterwards)."""
        if on_date < self.purchase_date.replace(day=1):
            return Decimal("0")
        if self.sold_on and on_date >= self.sold_on:
            return Decimal("0")
        value = self.price
        for i in range(on_date.year - self.purchase_date.year):
            rate = self.first_year_rate if i == 0 else self.yearly_rate
            value = value - value * rate / 100
        return value.quantize(Decimal("0.01"))


class WidgetKey(models.Model):
    """A read-only key for home-screen widgets (Scriptable, KWGT...).

    It only opens /api/summary/ (a few totals). The key itself is shown once;
    only its SHA-256 is stored, so the database never contains it."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="widget_keys")
    name = models.CharField(_("name"), max_length=60)
    key_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.user})"


class FeeRule(models.Model):
    """Costs of a bank or broker, entered by the admin, used for estimates.

    Overnight financing of CFDs: every night a position is open the broker
    charges notional x yearly rate / 360 (e.g. Fineco long = 5.95% + the
    interbank rate of the currency). The real charges arrive as movements;
    these rates only estimate what open positions cost while they are held."""

    account = models.OneToOneField(Account, on_delete=models.CASCADE, related_name="fees",
                                   verbose_name=_("account"))
    overnight_net_of_margin = models.BooleanField(
        _("overnight charged on the value net of the margin"), default=True,
        help_text=_("Fineco: yes. Otherwise on the whole position value."))
    commission_fixed = models.DecimalField(_("commission per trade (EUR)"), max_digits=8,
                                           decimal_places=2, default=0)
    commission_pct = models.DecimalField(_("commission per trade, % of value"), max_digits=6,
                                         decimal_places=3, default=0)
    stamp_duty_pct = models.DecimalField(_("stamp duty, % a year of the holdings"),
                                         max_digits=6, decimal_places=3, default=0)
    yearly_fee = models.DecimalField(_("account fee per year (EUR)"), max_digits=8,
                                     decimal_places=2, default=0)
    note = models.CharField(_("note"), max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Fees of {self.account.name}"


class Currency(models.Model):
    """A currency the app offers. `ecb`: the daily rate download covers it
    (Frankfurter / ECB); otherwise the admin types its rates by hand."""

    code = models.CharField(_("code"), max_length=3, primary_key=True)
    name = models.CharField(_("name"), max_length=60, blank=True)
    ecb = models.BooleanField(_("rates downloaded"), default=True)
    active = models.BooleanField(_("active"), default=True)
    sort_order = models.PositiveIntegerField(_("order"), default=100)

    class Meta:
        ordering = ["sort_order", "code"]
        verbose_name_plural = _("currencies")

    def __str__(self):
        return self.code


class SiteSettings(models.Model):
    """App-wide settings chosen by the admin (one row)."""

    # Menu entries in order (keys of ledger.access.NAV); missing ones go last.
    nav_order = models.JSONField(default=list, blank=True)
    # Up to 4 entries for the phone's bottom bar (the + button sits in the middle).
    mobile_tabs = models.JSONField(default=list, blank=True)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class TextTranslation(models.Model):
    """A machine translation of a free text (description, note), stored once."""

    source_hash = models.CharField(max_length=40, db_index=True)
    source_lang = models.CharField(max_length=8, blank=True)
    target = models.CharField(max_length=8)
    text = models.CharField(max_length=1000)
    # "" = LibreTranslate; otherwise the AI that made it, e.g. "groq:openai/gpt-oss-120b".
    engine = models.CharField(max_length=60, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("source_hash", "target")]


class OvernightRule(models.Model):
    """How a broker charges a CFD / future held overnight (yearly %, /360 a night).

    cost % a year = (+reference, -reference or nothing) + addon. Positive = you
    pay, negative = you receive. The reference is the interest rate of the
    instrument's currency (ReferenceRate: Euribor 1M for EUR, overnight rate
    for the others). The most specific rule wins (type, side, EUR or not)."""

    ANY = "any"
    LONG, SHORT = "long", "short"
    EUR, NON_EUR = "eur", "non_eur"
    NONE, PLUS, MINUS = "none", "plus", "minus"
    SIDE_CHOICES = [(LONG, _("Long")), (SHORT, _("Short")), (ANY, _("Long and short"))]
    SCOPE_CHOICES = [(EUR, _("Traded in EUR")), (NON_EUR, _("Not traded in EUR")),
                     (ANY, _("Any currency"))]
    REF_CHOICES = [(PLUS, _("reference rate +")), (MINUS, _("− reference rate +")),
                   (NONE, _("flat"))]

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="overnight_rules")
    asset_class = models.CharField(_("instrument type"), max_length=10,
                                   choices=Instrument.ASSET_CLASS_CHOICES + [(ANY, _("Any"))],
                                   default=ANY)
    side = models.CharField(_("side"), max_length=5, choices=SIDE_CHOICES, default=ANY)
    currency_scope = models.CharField(_("currency"), max_length=8, choices=SCOPE_CHOICES,
                                      default=ANY)
    reference = models.CharField(_("formula"), max_length=5, choices=REF_CHOICES, default=PLUS)
    addon_pct = models.DecimalField(_("% a year"), max_digits=6, decimal_places=3, default=0)

    class Meta:
        ordering = ["account", "asset_class", "side", "currency_scope"]

    def matches(self, asset_class, side, currency):
        scope = self.EUR if currency == "EUR" else self.NON_EUR
        return (self.asset_class in (asset_class, self.ANY) and self.side in (side, self.ANY)
                and self.currency_scope in (scope, self.ANY))

    @property
    def specificity(self):
        return sum(v != self.ANY for v in (self.asset_class, self.side, self.currency_scope))

    def describe(self):
        if self.reference == self.PLUS:
            return f"ref + {self.addon_pct.normalize()}%"
        if self.reference == self.MINUS:
            return f"{self.addon_pct.normalize()}% − ref"
        return f"{self.addon_pct.normalize()}%"


class ReferenceRate(models.Model):
    """Interest rate of a currency used by brokers for overnight financing:
    Euribor 1M for EUR (ECB), SOFR for USD (New York Fed), or typed by hand."""

    currency = models.CharField(_("currency"), max_length=3)
    date = models.DateField(_("date"))
    rate_pct = models.DecimalField(_("rate % a year"), max_digits=7, decimal_places=4)
    source = models.CharField(_("source"), max_length=40, blank=True)

    class Meta:
        unique_together = [("currency", "date")]
        ordering = ["currency", "-date"]


class TaxSettings(models.Model):
    """How a person's work income is taxed (Net worth › Taxes). Off for who
    pays no tax on their salary. Only the Italian "regime forfettario" for
    now: tax and INPS on income received x the coefficient of the activity."""

    FORFETTARIO = "forfettario"
    REGIME_CHOICES = [(FORFETTARIO, _("Italy – regime forfettario"))]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="tax_settings")
    enabled = models.BooleanField(_("estimate the taxes on my work income"), default=False)
    regime = models.CharField(_("tax system"), max_length=20, choices=REGIME_CHOICES,
                              default=FORFETTARIO)
    coefficient_pct = models.DecimalField(
        _("profitability coefficient %"), max_digits=5, decimal_places=2, default=Decimal("78"),
        help_text=_("Of the ATECO code: 78% for most professionals, 67% for IT services, "
                    "40% for shops…"))
    tax_rate_pct = models.DecimalField(
        _("substitute tax %"), max_digits=5, decimal_places=2, default=Decimal("5"),
        help_text=_("5% the first five years for a new activity, then 15%."))
    inps_pct = models.DecimalField(
        _("INPS contributions %"), max_digits=5, decimal_places=2, default=Decimal("26.07"),
        help_text=_("Gestione separata 26.07% (2025). Artisans and traders pay differently."))
    work_categories = models.ManyToManyField(
        "Category", blank=True, related_name="+", verbose_name=_("work income categories"),
        help_text=_("Money in under these categories is work income. A general category "
                    "counts all its specific ones; to leave one out (e.g. NASPI), tick only "
                    "the specific ones you want. Everything else (transfers, gifts, "
                    "refunds) is not taxed."))
    start_year = models.PositiveSmallIntegerField(
        _("first year of the activity"), null=True, blank=True,
        help_text=_("The year the partita IVA was opened: work income before it is not "
                    "counted (a salary as an employee), and the first year has no "
                    "advance payments."))
    payment_categories = models.ManyToManyField(
        "Category", blank=True, related_name="+", verbose_name=_("tax payment categories"),
        help_text=_("Money out under these categories is the taxes paid (the F24): the "
                    "year's taxes to pay take them off. E.g. Work › Taxes; not the "
                    "accountant's fee."))

    def __str__(self):
        return f"Tax settings of {self.user}"


class TaxYearFigures(models.Model):
    """The work taxes to pay in a year as the accountant (e.g. Fiscozen) gave
    them: they replace the estimate of that year when set."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="tax_figures")
    year = models.PositiveSmallIntegerField()
    balance = models.DecimalField(_("balance of the year before"), max_digits=12,
                                  decimal_places=2, null=True, blank=True)
    advance_june = models.DecimalField(_("first advance (June)"), max_digits=12,
                                       decimal_places=2, null=True, blank=True)
    advance_nov = models.DecimalField(_("second advance (November)"), max_digits=12,
                                      decimal_places=2, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "year"], name="tax_figures_once")]

    def __str__(self):
        return f"Tax figures {self.year} of {self.user}"


class BankDocument(models.Model):
    """A file kept for reference: a bank statement or a movements list, as the
    bank gave it. Not imported: only stored, listed and opened on the Review
    page."""

    STATEMENT = "statement"
    MOVEMENTS = "movements"
    OTHER = "other"
    KIND_CHOICES = [(STATEMENT, _("Statement")), (MOVEMENTS, _("Movements list")),
                    (OTHER, _("Other"))]

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="documents",
                                verbose_name=_("account"))
    kind = models.CharField(_("type"), max_length=10, choices=KIND_CHOICES, default=OTHER)
    file = models.FileField(upload_to="documents/%Y/")
    filename = models.CharField(max_length=255)
    size = models.PositiveIntegerField(default=0)
    sha256 = models.CharField(max_length=64, db_index=True)
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                    null=True, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    # Last check against the app (doc_check.Result.summary), for the badge.
    check_result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = [models.F("period_end").desc(nulls_last=True), "-uploaded_at"]

    def __str__(self):
        return f"{self.account.name}: {self.filename}"


class AIUsage(models.Model):
    """AI calls of one day (UTC): requests, tokens, and the last rate limit
    hit. Shown on the admin's Profile. Groq's daily limits count the last 24
    hours, not the calendar day: `by_hour` ({"0".."23": [tokens, requests]})
    lets the app sum the same window (ai.last_24h)."""

    day = models.DateField()
    provider = models.CharField(max_length=20)
    model = models.CharField(max_length=80)
    requests = models.PositiveIntegerField(default=0)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    limited = models.PositiveIntegerField(default=0)              # 429 answers
    last_limit_at = models.DateTimeField(null=True, blank=True)
    last_limit_daily = models.BooleanField(default=False)
    # Groq's own counters from the last answer (requests left today, of how many).
    remaining_requests = models.PositiveIntegerField(null=True, blank=True)
    limit_requests = models.PositiveIntegerField(null=True, blank=True)
    by_hour = models.JSONField(default=dict, blank=True)
    # What Groq itself said when it refused a request ("Used 199734" tokens in
    # the last 24 hours), and when.
    groq_used = models.PositiveIntegerField(null=True, blank=True)
    groq_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-day"]
        constraints = [models.UniqueConstraint(fields=["day", "provider", "model"],
                                               name="ai_usage_one_row_a_day")]

    @property
    def tokens(self):
        return self.input_tokens + self.output_tokens


def _first_of_this_month():
    return timezone.localdate().replace(day=1)


class Budget(models.Model):
    """A monthly limit for a category (general: all its specific ones; or one
    specific category), for the household or for one person. See budgets.py."""

    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="budgets",
                                 verbose_name=_("category"))
    amount = models.DecimalField(_("monthly limit"), **MONEY)
    currency = models.CharField(_("currency"), max_length=3)
    # Empty = the household: everybody's spending on the accounts the viewer sees.
    person = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                               on_delete=models.CASCADE, related_name="+",
                               verbose_name=_("for"))
    carry_over = models.BooleanField(_("carry over"), default=False)
    # The first month counted (what is carried over starts here).
    start = models.DateField(_("from"), default=_first_of_this_month)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name="+")

    class Meta:
        ordering = ["category__parent__name_en", "category__name_en", "id"]

    def __str__(self):
        return f"{self.category} {self.amount} {self.currency}"


class ExpectedPayment(models.Model):
    """A payment (or income) that should come every month: rent before the
    16th, a subscription, the salary. The monthly checklist ticks it when a
    matching movement is on the account (checklist.py)."""

    OUT, IN = "out", "in"
    DIRECTION_CHOICES = [(OUT, _("Money out")), (IN, _("Money in"))]

    name = models.CharField(_("name"), max_length=80)
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="expected",
                                verbose_name=_("account"))
    direction = models.CharField(_("type"), max_length=3, choices=DIRECTION_CHOICES,
                                 default=OUT)
    amount = models.DecimalField(_("amount"), **MONEY)          # in the account's currency
    tolerance = models.PositiveSmallIntegerField(_("tolerance %"), default=10)
    due_day = models.PositiveSmallIntegerField(_("due by day"))
    match_text = models.CharField(_("words in the bank text"), max_length=120, blank=True)
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL,
                                 verbose_name=_("category"))
    start = models.DateField(_("from"), default=_first_of_this_month)
    end = models.DateField(_("until"), null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name="+")
    # Movements the checklist found but the user said are not this payment.
    not_matches = models.ManyToManyField("Transaction", blank=True, related_name="+")

    class Meta:
        ordering = ["due_day", "name"]

    def __str__(self):
        return self.name


class ChecklistTick(models.Model):
    """A checklist line ticked by hand (checklist.py).

    - `payment` + `month` (its first day): the expected payment is done that
      month, though the app does not find the movement (paid in cash, another
      account).
    - `account` + `month` (a last day): nothing to import for the account up
      to that day (it was not used)."""

    payment = models.ForeignKey(ExpectedPayment, null=True, blank=True, on_delete=models.CASCADE,
                                related_name="ticks")
    account = models.ForeignKey(Account, null=True, blank=True, on_delete=models.CASCADE,
                                related_name="checklist_ticks")
    month = models.DateField()
    ticked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                  related_name="+")
    ticked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-month"]

    def __str__(self):
        return f"{self.payment or self.account} {self.month}"


class SavedFilter(models.Model):
    """Filters of a movement list (Transactions, Review) kept for one person
    (movement_filters.py): with a name, saved by them; without, one of the
    last ones used (RECENT kept). `query` is the filters' query string."""

    TRANSACTIONS, REVIEW = "transactions", "review"
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="saved_filters")
    page = models.CharField(max_length=20)
    name = models.CharField(_("name"), max_length=60, blank=True)
    query = models.TextField()
    used_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-used_at"]
        indexes = [models.Index(fields=["user", "page", "-used_at"])]

    def __str__(self):
        return self.name or self.query


class CategoryGuess(models.Model):
    """The AI's category for a movement without one (guess.py), shown on
    Review until the user uses it or files the movement otherwise. No
    category: the AI could not tell (kept, so it is not asked again)."""

    transaction = models.OneToOneField(Transaction, on_delete=models.CASCADE, related_name="guess")
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.CASCADE,
                                 related_name="+")
    description = models.CharField(max_length=60, blank=True)
    sure = models.BooleanField(default=False)
    engine = models.CharField(max_length=60, blank=True)
    made_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.transaction_id} → {self.category}"
