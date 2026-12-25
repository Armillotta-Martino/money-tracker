"""Forms: quick add, edit a movement, import upload, accounts, assets, trades,
fees and overnight rules, categories, profile. Choices are always limited to
what the user may use (accounts, specific categories, active currencies).
"""

import io
from decimal import Decimal

from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.db.models import Q
from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import currencies
from .models import (Account, Asset, Budget, Category, ExpectedPayment, FeeRule, OvernightRule, Instrument,
                     NetWorthGoal, Profile,
                     Split, TaxSettings, TaxYearFigures, Trade, Transaction)


def check_decimals(form, field, amount, account):
    """More than 2 decimals only on crypto accounts (0.12345 ETH)."""
    if amount is None or account is None or account.kind == Account.CRYPTO:
        return
    if amount != amount.quantize(Decimal("0.01")):
        form.add_error(field, _("At most 2 decimals (more only for crypto accounts)."))


class LockoutAuthenticationForm(AuthenticationForm):
    """The login form, saying so when the account is locked for a while."""

    def clean(self):
        from . import security
        if security.refused(self.request, self.cleaned_data.get("username")):
            raise forms.ValidationError(
                _("Too many wrong passwords: wait 15 minutes and try again."), code="locked")
        return super().clean()


class QuickAddForm(forms.Form):
    direction = forms.ChoiceField(
        label=_("Type"),
        choices=[("out", _("Expense")), ("in", _("Income")), ("transfer", _("Transfer"))],
        initial="out",
        widget=forms.RadioSelect,
    )
    amount = forms.DecimalField(label=_("Amount"), min_value=Decimal("0.00000001"),
                                decimal_places=8, max_digits=20,
                                widget=forms.NumberInput(attrs={
                                    "inputmode": "decimal", "autofocus": True,
                                    "step": "any", "placeholder": "0.00"}))
    currency = forms.ChoiceField(label=_("Currency"))
    account = forms.ModelChoiceField(label=_("Account"), queryset=Account.objects.none())
    category = forms.ModelChoiceField(label=_("Category"), queryset=Category.objects.none(),
                                      required=False)
    date = forms.DateField(label=_("Date"), initial=timezone.localdate,
                           # The phone date picker only accepts YYYY-MM-DD.
                           widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    description = forms.CharField(label=_("Description"), required=False, max_length=255)
    charged_amount = forms.DecimalField(
        label=_("Amount charged by the bank (optional)"), required=False,
        min_value=Decimal("0.01"), decimal_places=2,
        help_text=_("Only when paying in another currency. Leave empty to "
                    "estimate it with today's exchange rate."),
        widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.01"}))
    # Transfer: the account the money went to, and what arrived there.
    to_account = forms.ModelChoiceField(label=_("To account"), queryset=Account.objects.none(),
                                        required=False)
    received_amount = forms.DecimalField(
        label=_("Amount received"), required=False, min_value=Decimal("0.00000001"),
        decimal_places=8, max_digits=20,
        help_text=_("In the currency of the account it went to. Leave empty to "
                    "estimate it with that day's exchange rate."),
        widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "any"}))
    who = forms.ChoiceField(label=_("Who spent it"), required=False,
                            help_text=_("Normally the owner of the account. Change it when "
                                        "one paid with the other's card, or for a shared "
                                        "expense."))
    client_uuid = forms.UUIDField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["who"].choices = who_choices()
        accounts = Account.objects.usable_by(user).filter(is_active=True)
        self.fields["account"].queryset = accounts
        self.fields["to_account"].queryset = accounts
        self.fields["category"].queryset = Category.objects.specific()
        self.fields["currency"].choices = currencies.choices(
            extra=[a.currency for a in accounts if a.kind == Account.CRYPTO])

        profile = Profile.objects.get(user=user)
        default = profile.default_account
        if default and accounts.filter(pk=default.pk).exists():
            self.fields["account"].initial = default
            self.fields["currency"].initial = default.currency
        else:
            self.fields["currency"].initial = profile.display_currency

    def clean(self):
        data = super().clean()
        if data.get("currency") and data.get("account") and data["currency"] == data["account"].currency:
            check_decimals(self, "amount", data.get("amount"), data.get("account"))
        elif (data.get("amount") is not None and data.get("currency") not in currencies.crypto_codes()
              and data["amount"] != data["amount"].quantize(Decimal("0.01"))):
            self.add_error("amount", _("At most 2 decimals (more only for crypto accounts)."))
        if data.get("direction") == "transfer":
            to = data.get("to_account")
            if to is None:
                self.add_error("to_account", _("Choose the account the money went to."))
            elif to == data.get("account"):
                self.add_error("to_account", _("Choose another account than the one it left."))
            else:
                check_decimals(self, "received_amount", data.get("received_amount"), to)
        return data


class CategoryForm(forms.ModelForm):
    """A category of the Categories page. Empty "general category" = it is a
    general one; names left empty are filled in by the AI (when set)."""

    class Meta:
        model = Category
        fields = ["parent", "name_en", "name_it", "name_th", "icon", "counts_as_spending",
                  "is_internal_transfer", "is_trading", "is_asset_purchase"]
        help_texts = {
            "counts_as_spending": _("Shown as spending in reports (not for income, savings…)."),
            "is_internal_transfer": _("Money moved between your own accounts: left out of "
                                      "income and spending."),
            "is_trading": _("Investments and their results: left out of spending, shown "
                            "in Profit and loss."),
            "is_asset_purchase": _("Buying something that keeps value (Net worth › Assets)."),
        }

    def __init__(self, *args, **kwargs):
        from . import languages
        super().__init__(*args, **kwargs)
        generals = Category.objects.filter(parent__isnull=True)
        if self.instance.pk:
            generals = generals.exclude(pk=self.instance.pk)
        self.fields["parent"].queryset = generals
        self.fields["parent"].label = _("General category")
        self.fields["parent"].empty_label = _("– none: this is a general category –")
        self.fields["name_it"].help_text = self.fields["name_th"].help_text = _(
            "Leave empty to have it translated.")
        self.extra_languages = []
        for item in languages.added():
            key = f"name_{item['code']}"
            self.fields[key] = forms.CharField(
                label=_("name (%(language)s)") % {"language": item["name"]}, max_length=80,
                required=False, initial=(self.instance.names or {}).get(item["code"], ""))
            self.extra_languages.append(item["code"])

    def clean_parent(self):
        from .models import Transaction
        parent = self.cleaned_data.get("parent")
        if parent and self.instance.pk and self.instance.children.exists():
            raise forms.ValidationError(_(
                "It has specific categories: move them first, or keep it general."))
        if (parent is None and self.instance.pk and self.instance.parent_id
                and Transaction.objects.filter(category=self.instance).exists()):
            raise forms.ValidationError(_(
                "It has movements, which need a specific category: keep a general "
                "category above it."))
        return parent

    def clean(self):
        data = super().clean()
        name, parent = data.get("name_en"), data.get("parent")
        if name:
            same = Category.objects.filter(parent=parent, name_en__iexact=name.strip())
            if self.instance.pk:
                same = same.exclude(pk=self.instance.pk)
            if same.exists():
                self.add_error("name_en", _("There is already a category with this name here."))
        return data

    def save(self, commit=True):
        cat = super().save(commit=False)
        names = dict(cat.names or {})
        for code in self.extra_languages:
            value = self.cleaned_data.get(f"name_{code}", "").strip()
            if value:
                names[code] = value
            else:
                names.pop(code, None)
        cat.names = names
        if commit:
            cat.save()
        return cat


class ImportUploadForm(forms.Form):
    file = forms.FileField(
        label=_("Statement file"),
        help_text=_("PDF, Excel or CSV from Fineco, Hype, Trade Republic, Bangkok Bank, KBank, Krungsri or SCB."),
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.xlsx,.csv"}))
    password = forms.CharField(
        label=_("PDF password"), required=False, strip=False,
        help_text=_("Only for protected PDFs (Thai banks). It is used to open the file "
                    "and never saved."),
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}, render_value=False))
    account = forms.ModelChoiceField(
        label=_("Account"), queryset=Account.objects.none(), required=False,
        empty_label=_("Automatic – from the account number on the statement"))
    parser = forms.ChoiceField(label=_("Statement format"))

    def __init__(self, *args, user, **kwargs):
        from .importers import PARSER_CHOICES

        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = Account.objects.usable_by(user).filter(is_active=True)
        self.fields["parser"].choices = [
            (key, _("Automatic") if key == "auto" else label) for key, label in PARSER_CHOICES]


class ProfileForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["language", "display_currency", "default_account"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = self.instance.user
        self.fields["default_account"].queryset = Account.objects.usable_by(user)
        self.fields["display_currency"] = forms.ChoiceField(
            label=_("display currency"),
            choices=currencies.choices())
        self.fields["language"] = forms.ChoiceField(label=_("language"),
                                                    choices=settings.LANGUAGES)


DATE_WIDGET = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class AssetForm(forms.ModelForm):
    class Meta:
        model = Asset
        fields = ["name", "purchase_date", "price", "currency", "first_year_rate",
                  "yearly_rate", "visibility", "sold_on", "note"]
        widgets = {"purchase_date": DATE_WIDGET, "sold_on": DATE_WIDGET}
        help_texts = {
            "first_year_rate": _("Value lost on the first 1 January, e.g. 20 for a laptop."),
            "yearly_rate": _("Value lost on every following 1 January, e.g. 3."),
            "sold_on": _("Leave empty while you still have it."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"] = forms.ChoiceField(
            label=_("Currency"), choices=currencies.choices())


class NetWorthGoalForm(forms.ModelForm):
    """The goal of the Net worth page."""

    class Meta:
        model = NetWorthGoal
        fields = ["spend", "amount", "currency", "withdrawal", "saving", "by"]
        widgets = {"by": forms.DateInput(attrs={"type": "month"}, format="%Y-%m")}
        help_texts = {
            "spend": _("What you want to live on, in today's money. The goal is worked out: "
                       "spending x 12 / withdrawal rate."),
            "amount": _("Instead of the spending: a net worth you choose yourself."),
            "withdrawal": _("How much of the money you take out every year. 4% is the usual rule "
                            "for 30 years, 3% to 3.5% to be safer for longer."),
            "saving": _("What you add every month until then. Do not count what the money earns."),
            "by": _("The month you want to live on it. Needed for the \"relax a bit\" line."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"] = forms.ChoiceField(label=_("Currency"),
                                                    choices=currencies.choices())
        self.fields["by"].input_formats = ["%Y-%m", "%Y-%m-%d"]
        self.fields["amount"].required = False
        self.fields["withdrawal"].label = _("Withdrawal rate, % a year")
        rates = {"ret": (_("Return, % a year"),
                         _("What the money earns, after its costs and taxes, before inflation.")),
                 "infl": (_("Inflation, % a year"), _("Shared with the FIRE page, like the return."))}
        for name, (label, text) in rates.items():
            self.fields[name] = forms.DecimalField(
                label=label, help_text=text, min_value=0, max_value=30, decimal_places=2,
                required=False)
        for name, low, high in (("withdrawal", "0.5", "20"),):
            field = self.fields[name]
            field.min_value, field.max_value = Decimal(low), Decimal(high)
            field.validators += [MinValueValidator(Decimal(low)), MaxValueValidator(Decimal(high))]
        self.fields["saving"].validators.append(MinValueValidator(0))
        self.order_fields(["spend", "amount", "currency", "by", "withdrawal", "saving", "ret",
                           "infl"])
        self._start_values()

    def _start_values(self):
        """What is used now, also when it comes from the FIRE page."""
        from . import fx, goal
        if self.instance.spend:
            self.initial["amount"] = None           # it is worked out
        try:
            plan = goal.plan_of(self.instance, timezone.localdate())
        except fx.RateNotFound:
            return
        self.initial |= {"withdrawal": round(plan.withdrawal_pct, 2), "saving": plan.saving,
                         "ret": round(plan.nominal * 100, 2),
                         "infl": round(plan.inflation * 100, 2)}

    def _above_zero(self, name):
        amount = self.cleaned_data[name]
        if amount is not None and amount <= 0:
            raise forms.ValidationError(_("Enter an amount above zero."))
        return amount

    def clean_amount(self):
        return self._above_zero("amount")

    def clean_spend(self):
        return self._above_zero("spend")

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        spend, amount = data.get("spend"), data.get("amount")
        if bool(spend) == bool(amount):
            raise forms.ValidationError(_("Fill in the spending or the amount, one of the two."))
        if spend:
            # Without a rate typed, the one of the FIRE page is used and kept.
            rate = data.get("withdrawal") or Decimal(str(self.initial.get("withdrawal") or 4))
            data["withdrawal"] = rate.quantize(Decimal("0.01"))
            data["amount"] = (spend * 12 * 100 / data["withdrawal"]).quantize(Decimal("0.01"))
            if data["amount"] >= Decimal(10) ** 12:
                raise forms.ValidationError(_("This amount is too big."))
        return data

    def save(self, commit=True):
        """The return and the inflation are kept on the FIRE page."""
        from .models import FireSettings
        rates = {k: format(self.cleaned_data[k].normalize(), "f") for k in ("ret", "infl")
                 if self.cleaned_data.get(k) is not None and k in self.changed_data}
        if rates:
            fire, _new = FireSettings.objects.get_or_create(user=self.instance.user)
            fire.simulator = (fire.simulator or {}) | rates
            fire.save()
        return super().save(commit)

    def clean_by(self):
        from .networth import month_end
        by = self.cleaned_data["by"]
        if by is None:
            return None
        by = month_end(by.year, by.month)
        if by < timezone.localdate():
            raise forms.ValidationError(_("Choose this month or a later one."))
        if by.year > timezone.localdate().year + 100:
            raise forms.ValidationError(_("This date is too far away."))
        return by


class BudgetForm(forms.ModelForm):
    """A monthly limit for a category (Budgets page)."""

    class Meta:
        model = Budget
        fields = ["category", "amount", "currency", "person", "carry_over", "start"]
        widgets = {"start": forms.DateInput(attrs={"type": "month"}, format="%Y-%m")}
        help_texts = {
            "category": _("A general category counts all its specific ones."),
            "carry_over": _("What is left at the end of a month is added to the next one; "
                            "what is overspent is taken off."),
            "start": _("The first month counted."),
        }

    def __init__(self, *args, user=None, **kwargs):
        from django.contrib.auth import get_user_model
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = (
            Category.objects.select_related("parent")
            .exclude(is_internal_transfer=True).exclude(is_trading=True)
            .exclude(parent__is_internal_transfer=True).exclude(parent__is_trading=True))
        self.fields["category"].label_from_instance = lambda c: f"{c.display_icon} {c}"
        self.fields["currency"] = forms.ChoiceField(label=_("Currency"),
                                                    choices=currencies.choices())
        if not self.instance.pk and user is not None:
            self.fields["currency"].initial = Profile.objects.get(user=user).display_currency
        people = get_user_model().objects.filter(is_active=True).order_by("username")
        if user is not None and not user.is_staff:
            people = people.filter(pk=user.pk)
        self.fields["person"].queryset = people
        self.fields["person"].label_from_instance = person_name
        self.fields["person"].empty_label = _("Household (everybody)")
        self.fields["start"].input_formats = ["%Y-%m", "%Y-%m-%d"]

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount is not None and amount <= 0:
            raise forms.ValidationError(_("Enter an amount above zero."))
        return amount

    def clean_start(self):
        start = self.cleaned_data["start"]
        return start.replace(day=1) if start else start


class ExpectedPaymentForm(forms.ModelForm):
    """A payment that should come every month (Checklist page)."""

    class Meta:
        model = ExpectedPayment
        fields = ["name", "account", "direction", "amount", "due_day", "match_text",
                  "category", "tolerance", "start", "end"]
        widgets = {"start": forms.DateInput(attrs={"type": "month"}, format="%Y-%m"),
                   "end": forms.DateInput(attrs={"type": "month"}, format="%Y-%m")}
        help_texts = {
            "amount": _("In the account's currency."),
            "match_text": _("Optional: words the bank writes for it, e.g. the landlord's "
                            "name. Without words or category any movement with the amount "
                            "counts."),
            "category": _("Optional: only movements of this category (a general one "
                          "counts its specific ones)."),
            "tolerance": _("How much the amount may differ, e.g. 10."),
            "start": _("The first month it is expected."),
            "end": _("Empty while it goes on. Moving house? Set the last month here and "
                     "add the new payment."),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        accounts = Account.objects.filter(is_active=True)
        if user is not None:
            accounts = (Account.objects.visible_to(user) if user.is_staff
                        else Account.objects.usable_by(user)).filter(is_active=True)
        self.fields["account"].queryset = accounts
        self.fields["category"].queryset = Category.objects.select_related("parent")
        self.fields["category"].label_from_instance = lambda c: f"{c.display_icon} {c}"
        self.fields["due_day"].min_value = 1
        self.fields["due_day"].max_value = 31
        self.fields["due_day"].widget.attrs.update({"min": 1, "max": 31})
        for name in ("start", "end"):
            self.fields[name].input_formats = ["%Y-%m", "%Y-%m-%d"]

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount is not None and amount <= 0:
            raise forms.ValidationError(_("Enter an amount above zero."))
        return amount

    def clean_due_day(self):
        day = self.cleaned_data["due_day"]
        if day is not None and not 1 <= day <= 31:
            raise forms.ValidationError(_("A day from 1 to 31."))
        return day

    def clean(self):
        data = super().clean()
        for name in ("start", "end"):
            if data.get(name):
                data[name] = data[name].replace(day=1)
        if data.get("start") and data.get("end") and data["end"] < data["start"]:
            self.add_error("end", _("Before the first month."))
        return data


class TradeForm(forms.ModelForm):
    """A buy or sell at the broker. Counter value and margin are optional:
    they are computed from quantity, price and exchange rate."""

    class Meta:
        model = Trade
        fields = ["account", "instrument", "date", "side", "quantity", "price", "fx_rate",
                  "counter_value_eur", "margin_pct", "note"]
        widgets = {"date": DATE_WIDGET}
        help_texts = {
            "fx_rate": _("Units of the instrument currency for 1 EUR (Fineco \"Cambio\"). "
                         "Leave empty for the rate of that day."),
            "counter_value_eur": _("Leave empty to compute it."),
            "margin_pct": _("CFD and futures only; empty = the instrument's default."),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        # Crypto accounts are inactive on purpose (their worth comes from the
        # trades, not a cash balance), but they hold the crypto trades.
        accounts = Account.objects.usable_by(user).filter(
            Q(is_active=True) | Q(kind=Account.CRYPTO))
        if self.instance.pk:
            accounts = accounts | Account.objects.filter(pk=self.instance.account_id)
        self.fields["account"].queryset = accounts.distinct()
        self.fields["instrument"].queryset = Instrument.objects.all()
        self.fields["counter_value_eur"].required = False
        self.fields["quantity"].widget.attrs.update({"step": "any", "inputmode": "decimal"})
        self.fields["price"].widget.attrs.update({"step": "any", "inputmode": "decimal"})
        if self.instance.pk:
            self.initial["quantity"] = self.instance.quantity.normalize()
        self.fields["fx_rate"].required = False

    def clean(self):
        data = super().clean()
        inst, qty, price, rate = (data.get(k) for k in ("instrument", "quantity", "price",
                                                        "fx_rate"))
        if qty is not None and qty <= 0:
            self.add_error("quantity", _("Must be more than zero."))
        if rate is not None and rate <= 0:
            self.add_error("fx_rate", _("Must be more than zero."))
        # Empty, or 1 for a non-EUR instrument (the old default, that counted
        # dollars as euros): the rate of that day.
        if inst and data.get("date") and (rate is None or (rate == 1 and inst.currency != "EUR")):
            from . import fx
            try:
                rate = fx.rate_on("EUR", inst.currency, data["date"]).quantize(Decimal("0.000001"))
            except fx.RateNotFound:
                rate = None
                self.add_error("fx_rate", _("No exchange rate for that day: type the one of "
                                            "the broker."))
            data["fx_rate"] = rate
        old = self.instance if self.instance.pk else None
        if (old is not None and data.get("counter_value_eur") == old.counter_value_eur
                and (qty != old.quantity or price != old.price or rate != old.fx_rate)):
            data["counter_value_eur"] = None     # edited quantity / price: compute it again
        if inst and qty and price is not None and rate and data.get("counter_value_eur") is None:
            data["counter_value_eur"] = (qty * price * inst.multiplier / rate).quantize(
                Decimal("0.01"))
        if inst and inst.is_leveraged and data.get("margin_pct") is None:
            data["margin_pct"] = inst.default_margin
        return data


class TaxSettingsForm(forms.ModelForm):
    """Profile › Work taxes."""

    class Meta:
        model = TaxSettings
        fields = ["enabled", "regime", "start_year", "coefficient_pct", "tax_rate_pct",
                  "inps_pct", "work_categories", "payment_categories"]
        widgets = {"work_categories": forms.CheckboxSelectMultiple,
                   "payment_categories": forms.CheckboxSelectMultiple}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Every category, each general one followed by its specific ones: a
        # general one covers all of them, a specific one only itself (e.g.
        # Work › Salary without Work › NASPI).
        from django.db.models import F
        from django.db.models.functions import Coalesce
        field = self.fields["work_categories"]
        field.queryset = (Category.objects.select_related("parent")
                          .order_by(Coalesce("parent__name_en", "name_en"),
                                    F("parent_id").asc(nulls_first=True), "name_en"))
        field.label_from_instance = (
            lambda c: f"{c.parent.name} › {c.name}" if c.parent_id else c.name)
        pay = self.fields["payment_categories"]
        pay.queryset = field.queryset
        pay.label_from_instance = field.label_from_instance


class TaxYearFiguresForm(forms.ModelForm):
    """Work taxes › the amounts of a year from the accountant (empty: estimate)."""

    class Meta:
        model = TaxYearFigures
        fields = ["balance", "advance_june", "advance_nov"]
        widgets = {f: forms.NumberInput(attrs={"step": "0.01", "min": "0", "inputmode": "decimal"})
                   for f in ["balance", "advance_june", "advance_nov"]}


class InstrumentForm(forms.ModelForm):
    """A CFD, future, stock / ETF or crypto that can be traded."""

    class Meta:
        model = Instrument
        fields = ["name", "kind", "asset_class", "symbol", "currency", "multiplier",
                  "default_margin", "price_symbol"]
        help_texts = {
            "multiplier": _("Value of 1 contract = price x multiplier (e.g. 50 for the "
                            "E-mini S&P 500 future, 1 for shares and CFDs)."),
            "price_symbol": _("Yahoo Finance symbol for the daily price, e.g. NFLX, ^GSPC, "
                              "ES=F (S&P 500 future), ETH-EUR. Empty = no automatic price."),
            "asset_class": _("What a CFD or future is on: it sets the overnight cost."),
            "default_margin": _("CFDs and futures: margin % used when a trade has none."),
        }

    def clean_currency(self):
        return self.cleaned_data["currency"].strip().upper()


class SplitForm(forms.ModelForm):
    class Meta:
        model = Split
        fields = ["instrument", "date", "ratio"]
        widgets = {"date": DATE_WIDGET}

    def clean_ratio(self):
        ratio = self.cleaned_data["ratio"]
        if ratio <= 0:
            raise forms.ValidationError(_("Must be more than zero."))
        return ratio


class TradesUploadForm(forms.Form):
    """Fineco "Lista titoli" (Movimenti Dossier Titoli) export."""

    file = forms.FileField(label=_("Fineco securities list (Excel)"))
    account = forms.ModelChoiceField(label=_("Account"), queryset=Account.objects.none())

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Account.objects.usable_by(user).filter(is_active=True)
        self.fields["account"].queryset = qs
        fineco = qs.filter(name__icontains="fineco").first()
        if fineco:
            self.fields["account"].initial = fineco.pk


def person_name(user):
    """How a person is shown: first name, else the username with a capital."""
    return (user.first_name or user.get_username()).capitalize() if user else ""


def who_choices(owner=None):
    """Choices of "Who spent it": the account owner (the default), each
    person, or shared."""
    from django.contrib.auth import get_user_model
    first = (_("Account owner (%(name)s)") % {"name": person_name(owner)} if owner
             else _("Account owner"))
    return ([("", first)]
            + [(f"u{u.pk}", person_name(u))
               for u in get_user_model().objects.filter(is_active=True).order_by("username")]
            + [("shared", _("Shared"))])


def who_values(who, account):
    """(spent_by_id, shared_expense) for a "Who spent it" choice. The
    account owner is stored as empty: it follows the account."""
    who = who or ""
    spent_by = int(who[1:]) if who.startswith("u") and who[1:].isdigit() else None
    if spent_by == account.owner_id:
        spent_by = None
    return spent_by, who == "shared"


class TransactionEditForm(forms.ModelForm):
    """Edit any field of a movement. Amount is typed positive, with the
    direction (expense / income) chosen apart, as on the quick-add page."""

    direction = forms.ChoiceField(label=_("Type"), choices=[("out", _("Expense")),
                                                            ("in", _("Income"))],
                                  widget=forms.RadioSelect)
    amount_abs = forms.DecimalField(label=_("Amount"), min_value=Decimal("0"),
                                    decimal_places=8, max_digits=20,
                                    widget=forms.NumberInput(attrs={"step": "any",
                                                                    "inputmode": "decimal"}))
    original_abs = forms.DecimalField(
        label=_("Amount in the original currency"), min_value=Decimal("0"), decimal_places=8,
        max_digits=20, required=False,
        help_text=_("Only when paid in another currency than the account's. Up to 8 "
                    "decimals, for crypto (0.12345)."),
        widget=forms.NumberInput(attrs={"step": "any", "inputmode": "decimal"}))
    who = forms.ChoiceField(label=_("Who spent it"), required=False,
                            help_text=_("Normally the owner of the account. Change it when "
                                        "one paid with the other's card, or for a shared "
                                        "expense."))
    tags_text = forms.CharField(
        label=_("Tags"), required=False, max_length=300,
        help_text=_("Separated by commas, e.g. Thailand, Trip 2026. New names become new tags."),
        widget=forms.TextInput(attrs={"list": "tag-names", "autocomplete": "off"}))
    # Review's tick, for the admin only (Review is theirs); removed for others.
    checked = forms.BooleanField(label=_("Confirmed (checked on Review)"), required=False)

    class Meta:
        model = Transaction
        fields = ["date", "time", "account", "description", "category", "original_currency", "note"]
        widgets = {"date": DATE_WIDGET, "note": forms.Textarea(attrs={"rows": 2}),
                   # Optional; shown on Review to remember what it was.
                   "time": forms.TimeInput(attrs={"type": "time", "aria-label": _("Time (optional)")},
                                           format="%H:%M")}
        labels = {"original_currency": _("Original currency")}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        tx = self.instance
        self.fields["account"].queryset = Account.objects.usable_by(user)
        self.fields["category"].queryset = Category.objects.specific()
        self.fields["category"].required = False
        extra = [tx.original_currency or "EUR"]
        if tx.account_id and tx.account.kind == Account.CRYPTO:
            extra += currencies.crypto_codes()             # 0.12345 ETH
        self.fields["original_currency"] = forms.ChoiceField(
            label=_("Original currency"), choices=currencies.choices(extra=extra))
        owner = tx.account.owner if tx.account_id else user
        self.fields["who"].choices = who_choices(owner)
        self.fields["who"].initial = ("shared" if tx.shared_expense
                                      else f"u{tx.spent_by_id}" if tx.spent_by_id else "")
        self.user = user
        if user.is_staff:
            self.fields["checked"].initial = tx.confirmed
        else:
            del self.fields["checked"]
        if tx.pk:
            from . import tags
            self.fields["tags_text"].initial = tags.as_text(tx.tags.all())
            self.fields["direction"].initial = "in" if tx.amount > 0 else "out"
            self.fields["amount_abs"].initial = abs(tx.amount).normalize()
            if tx.original_currency != tx.account.currency:
                self.fields["original_abs"].initial = abs(tx.original_amount).normalize()

    def clean(self):
        data = super().clean()
        check_decimals(self, "amount_abs", data.get("amount_abs"), data.get("account"))
        return data

    def save(self, commit=True):
        tx = super().save(commit=False)
        sign = 1 if self.cleaned_data["direction"] == "in" else -1
        new_amount = sign * self.cleaned_data["amount_abs"]
        if new_amount != tx.amount:
            tx.amount_is_estimated = False
        tx.amount = new_amount
        tx.spent_by_id, tx.shared_expense = who_values(self.cleaned_data.get("who"), tx.account)
        if "checked" in self.fields and self.cleaned_data["checked"] != tx.confirmed:
            from django.utils import timezone
            tx.confirmed = self.cleaned_data["checked"]
            tx.confirmed_at = timezone.now() if tx.confirmed else None
        original = self.cleaned_data["original_abs"]
        if original is not None and tx.original_currency != tx.account.currency:
            # Paid in another currency: keep both amounts.
            tx.original_amount = sign * original
        else:
            tx.original_currency = tx.account.currency
            tx.original_amount = tx.amount
        if commit:
            from . import tags
            tx.save()
            tx.tags.set(tags.parse(self.cleaned_data.get("tags_text"), self.user))
        return tx


LOGO_MAX_BYTES = 2 * 1024 * 1024


class AccountForm(forms.ModelForm):
    """Account settings. The admin edits everything; the owner the look and
    the visibility of their own accounts."""

    OWNER_FIELDS = ["name", "visibility", "logo", "use_color", "color", "sort_order",
                    "show_on_overview", "is_active"]
    DEFAULT_COLOR = "#157a63"

    use_color = forms.BooleanField(label=_("Use a colour"), required=False)
    ADMIN_FIELDS = ["owner", "kind", "currency", "bank_ref", "old_refs", "opening_balance",
                    "opening_date", "statement_every"]

    class Meta:
        model = Account
        fields = ["name", "visibility", "logo", "color", "sort_order", "show_on_overview",
                  "is_active", "owner", "kind", "currency", "bank_ref", "old_refs", "opening_balance",
                  "opening_date", "statement_every"]
        widgets = {"color": forms.TextInput(attrs={"type": "color"}),
                   "visibility": forms.RadioSelect,
                   "opening_date": DATE_WIDGET}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        if not user.is_staff:
            for name in self.ADMIN_FIELDS:
                self.fields.pop(name)
        else:
            from django.contrib.auth import get_user_model
            self.fields["owner"].queryset = get_user_model().objects.filter(is_active=True)
            self.fields["currency"] = forms.ChoiceField(
                label=_("Currency"), choices=currencies.choices(
                    extra=[self.instance.currency, *currencies.crypto_codes()]))
        self.fields["color"].required = False
        # A colour picker cannot be empty: it shows the current colour, or the
        # app green; "Use a colour" decides whether it is saved.
        self.fields["use_color"].initial = bool(self.instance.color)
        self.initial["color"] = self.instance.color or self.DEFAULT_COLOR
        self.fields["logo"].help_text = _("PNG, JPG or WebP, up to 2 MB.")
        if not self.instance.pk:
            self.fields["owner"].required = False
            self.fields["owner"].initial = user.pk
        self.order_fields(self.OWNER_FIELDS + self.ADMIN_FIELDS)

    def clean(self):
        data = super().clean()
        if not data.get("use_color"):
            data["color"] = ""
            self.instance.color = ""
        return data

    def clean_color(self):
        value = (self.cleaned_data.get("color") or "").strip()
        if value and not (len(value) == 7 and value.startswith("#")
                          and all(c in "0123456789abcdefABCDEF" for c in value[1:])):
            raise forms.ValidationError(_("Use a colour like #1a5fb4."))
        return value

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        if not logo or not hasattr(logo, "content_type"):
            return logo                      # unchanged or cleared
        if logo.size > LOGO_MAX_BYTES:
            raise forms.ValidationError(_("The image is larger than 2 MB."))
        # Re-encode: a small PNG without metadata (and nothing else inside).
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        try:
            img = Image.open(logo)
            img.load()
        except Exception as e:
            raise forms.ValidationError(_("This is not an image.")) from e
        if img.format not in ("PNG", "JPEG", "WEBP"):
            raise forms.ValidationError(_("Use a PNG, JPG or WebP image."))
        img = img.convert("RGBA")
        img.thumbnail((256, 256))
        out = io.BytesIO()
        img.save(out, format="PNG", optimize=True)
        return SimpleUploadedFile("logo.png", out.getvalue(), content_type="image/png")


class FeeRuleForm(forms.ModelForm):
    class Meta:
        model = FeeRule
        fields = ["commission_fixed", "commission_pct", "stamp_duty_pct", "yearly_fee",
                  "overnight_net_of_margin", "note"]


class OvernightRuleForm(forms.ModelForm):
    class Meta:
        model = OvernightRule
        fields = ["asset_class", "side", "currency_scope", "reference", "addon_pct"]


OvernightRuleFormSet = forms.inlineformset_factory(
    Account, OvernightRule, form=OvernightRuleForm, extra=1, can_delete=True)
