"""Pages of the app.

Every view filters with Account.objects.visible_to(user) / usable_by(user), so
hidden data never leaves the server. Admin pages use @_staff_only. Page access
per user is checked by the middleware (ledger/access.py). Calculations live in
their own modules (reports, networth, pnl, transfers, …): views only collect
the input and render.
"""

from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction as db_transaction
from django.db.models import Count, Max, Min, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils import translation
from django.utils.formats import date_format, number_format
from django.utils.translation import gettext as _
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.utils.translation import ngettext
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_POST

from . import (access, budgets, charts, checklist, movement_filters, currencies, translate, fx, goal, importing, networth, pending, pnl, reports, trade_import, trading,
               transfers, voice, widgets)
from .importers.base import ParseError
from .forms import (AccountForm, AssetForm, FeeRuleForm, ImportUploadForm, ProfileForm, person_name, who_choices,
                    QuickAddForm, TradeForm, TradesUploadForm, TransactionEditForm)
from .models import (Account, Asset, BankDocument, Category, FeeRule, ImportBatch, NetWorthGoal,
                     Profile, Tag, Trade, Transaction)
from .tags import visible as tags_visible
from .services import add_transaction, add_transfer


ACCOUNT_ICONS = {Account.BANK: "bank", Account.CASH: "cash", Account.BROKER: "chart",
                 Account.CRYPTO: "coin", Account.EWALLET: "wallet"}


@login_required
def home(request):
    profile = Profile.objects.get(user=request.user)
    today = timezone.localdate()
    target = profile.display_currency
    convert = reports.Converter(target)

    groups = {}
    total = Decimal("0")
    # Only the user's own and the shared accounts: the other person's personal
    # accounts stay on Transactions (read-only). Bank accounts, cash wallets and
    # e-wallets: net worth (investments, assets, tax) is on its own page.
    mine = reports.report_accounts(request.user, "mine")
    for acc in mine.filter(
            is_active=True, show_on_overview=True,
            kind__in=[Account.BANK, Account.CASH, Account.EWALLET]).select_related("owner"):
        bal = acc.balance(today)
        in_target = convert(bal, acc.currency, today)
        if in_target is not None:
            total += in_target
        groups.setdefault(acc.get_kind_display(), []).append({
            "account": acc,
            "icon": ACCOUNT_ICONS.get(acc.kind, "wallet"),
            "balance": bal,
            "in_target": in_target,
            "mine": acc.owner_id == request.user.id,
            "read_only": acc.owner_id != request.user.id and acc.visibility != Account.SHARED,
            "editable": acc.owner_id == request.user.id or request.user.is_staff,
        })

    # Crypto accounts too, worth what they hold (inactive on purpose: no cash).
    for acc in mine.filter(show_on_overview=True, kind=Account.CRYPTO).select_related("owner"):
        holdings, value = _crypto_holdings(acc, today, convert)
        if not holdings:
            continue
        if value is not None:
            total += value
        groups.setdefault(acc.get_kind_display(), []).append({
            "account": acc, "icon": ACCOUNT_ICONS.get(acc.kind, "wallet"),
            "holdings": holdings, "in_target": value,
            "mine": acc.owner_id == request.user.id,
            "read_only": acc.owner_id != request.user.id and acc.visibility != Account.SHARED,
            "editable": acc.owner_id == request.user.id or request.user.is_staff,
        })
    month_start = today.replace(day=1)
    month = reports.summarize(request.user, month_start, today, target, accounts=mine)
    year = _year_overview(request.user, today, target, mine)
    recent = translate.attach(
        Transaction.objects.filter(account__in=mine)
        .select_related("account", "category", "category__parent", "transfer_peer__account",
                        "spent_by").prefetch_related("tags")[:6],
        profile.language)
    possible_transfers = 0
    health_lines = []
    if request.user.is_staff:   # the admin checks them on the Review page
        # The same count as the Review page (all of them, not only recent ones).
        possible_transfers = transfers.candidate_count(request.user)
        from . import health
        health_lines = health.summary()      # last morning self-check (check_health)
    return render(request, "ledger/home.html", {
        "groups": groups, "total": total, "target": target,
        "possible_transfers": possible_transfers, "health_lines": health_lines,
        "visible_ids": _visible_account_ids(request.user),
        "usable_ids": _usable_account_ids(request.user),
        "here": request.get_full_path(),
        "missing": sorted(convert.missing | set(month.missing_rates)),
        "month": month, "month_start": month_start, "recent": recent,
        "top_categories": month.by_category[:5],
        "budgets": budgets.statuses(request.user, today) if access.can_see(request.user, "budgets") else [],
        # This month's planned payments (the statements to import stay on the
        # Checklist page).
        "payments": (checklist.payments(request.user, month_start, today)
                     if access.can_see(request.user, "checklist") else []),
        "year": year,
    })


def _tag_totals(user, tag, target, movements=None):
    """What the movements with `tag` add up to, for the user (only the
    movements they can see)."""
    qs = movements if movements is not None else Transaction.objects.visible_to(user)
    qs = qs.filter(tags=tag)
    span = qs.aggregate(first=Min("date"), last=Max("date"))
    summary = reports.summarize(user, None, None, target, txs=qs)
    summary.count = qs.count()
    summary.first, summary.last = span["first"], span["last"]
    return summary


@login_required
def tags_view(request):
    """Tags: every tag with what its movements add up to; a new tag."""
    from . import tags as tags_mod
    if request.method == "POST":
        tag = tags_mod.get_or_create(request.POST.get("name", ""), request.user)
        if tag is None:
            messages.warning(request, _("Type a name."))
            return redirect("tags")
        return redirect("tag_edit", pk=tag.pk)
    target = Profile.objects.get(user=request.user).display_currency
    rows = []
    for tag in tags_mod.visible(request.user):
        total = _tag_totals(request.user, tag, target)
        rows.append({"tag": tag, "total": total})
    rows.sort(key=lambda r: (r["total"].last is None, -(r["total"].last or date.min).toordinal(),
                             r["tag"].name.lower()))
    return render(request, "ledger/tags.html", {"rows": rows, "target": target})


@login_required
def tag_edit(request, pk):
    """One tag: its total and categories, rename / delete, tag a date range."""
    from . import tags as tags_mod
    tag = get_object_or_404(tags_mod.visible(request.user), pk=pk)
    manage = tags_mod.can_manage(request.user, tag)
    usable = (Account.objects.visible_to(request.user) if request.user.is_staff
              else Account.objects.usable_by(request.user)).order_by("name")
    action = request.POST.get("action") if request.method == "POST" else None
    if action in ("rename", "delete") and not manage:
        raise Http404
    if action == "rename":
        name = tags_mod.clean_name(request.POST.get("name"))
        other = Tag.objects.filter(name__iexact=name).exclude(pk=tag.pk).first()
        if not name:
            messages.warning(request, _("Type a name."))
        elif other:
            # Same name as another tag: merge into it.
            tags_mod.add(other, tag.transactions.all())
            tag.delete()
            messages.success(request, _("Merged into %(name)s.") % {"name": other.name})
            return redirect("tag_edit", pk=other.pk)
        else:
            tag.name = name
            tag.save(update_fields=["name"])
            messages.success(request, _("Saved."))
        return redirect("tag_edit", pk=tag.pk)
    if action == "delete":
        tag.delete()
        messages.info(request, _("Deleted: the movements keep everything else."))
        return redirect("tags")
    if action == "range":
        start = _parse_date(request.POST.get("date_from", ""))
        end = _parse_date(request.POST.get("date_to", ""))
        ids = [int(i) for i in request.POST.getlist("accounts") if i.isdigit()]
        accounts = usable.filter(pk__in=ids) if ids else usable
        if not start or not end or end < start:
            messages.warning(request, _("Choose the first and the last day."))
        else:
            n = tags_mod.tag_range(request.user, tag, start, end, accounts)
            messages.success(request, ngettext("%(n)s movement tagged.", "%(n)s movements tagged.",
                                               n) % {"n": n})
        return redirect("tag_edit", pk=tag.pk)
    target = Profile.objects.get(user=request.user).display_currency
    total = _tag_totals(request.user, tag, target)
    return render(request, "ledger/tag_form.html", {
        "tag": tag, "total": total, "target": target, "accounts": usable, "manage": manage,
        "top": total.by_category[:12],
    })


@login_required
def checklist_view(request):
    """Monthly checklist: expected payments of a month (arrows for the others)
    and the statements still to import."""
    today = timezone.localdate()
    if request.method == "POST":
        _checklist_tick(request)
        return redirect(_safe_next(request, request.POST.get("next", ""), reverse("checklist")))
    month = checklist.month_start(today)
    raw = request.GET.get("month", "")
    try:
        year, mon = (int(x) for x in raw.split("-"))
        month = date(year, mon, 1)
    except ValueError:
        pass
    return render(request, "ledger/checklist.html", {
        "month": month, "today": today, "is_current": month == checklist.month_start(today),
        "prev": checklist.add_months(month, -1), "next": checklist.add_months(month, 1),
        "payments": checklist.payments(request.user, month, today),
        "files": checklist.files(request.user, today),
        "can_import": access.can_see(request.user, "imports"),
    })


def _checklist_tick(request):
    """Checklist: tick a line as done by hand, or take the tick back."""
    action = request.POST.get("action", "")
    pk = request.POST.get("pk", "")
    day = _parse_date(request.POST.get("day", ""))
    if not pk.isdigit():
        raise Http404
    if action in ("tick_payment", "untick_payment"):
        payment = get_object_or_404(checklist.visible_payments(request.user), pk=pk)
        if not checklist.can_edit(request.user, payment) or day is None:
            raise Http404
        if action == "tick_payment":
            checklist.tick_payment(request.user, payment, day)
            messages.success(request, _("Marked as done."))
        else:
            checklist.untick_payment(payment, day)
            messages.info(request, _("Not done any more."))
    elif action in ("not_this", "take_back"):
        payment = get_object_or_404(checklist.visible_payments(request.user), pk=pk)
        if not checklist.can_edit(request.user, payment) or day is None:
            raise Http404
        if action == "not_this":
            movement = get_object_or_404(
                Transaction.objects.filter(account=payment.account),
                pk=request.POST.get("movement", "") if request.POST.get("movement", "").isdigit() else 0)
            checklist.set_aside(payment, movement)
            messages.info(request, _("That movement is not this payment any more."))
        else:
            checklist.take_back(payment, day)
            messages.info(request, _("The movement is matched again."))
    elif action in ("tick_account", "untick_account"):
        account = get_object_or_404(Account.objects.visible_to(request.user), pk=pk)
        if not checklist.can_tick_account(request.user, account):
            raise Http404
        if action == "tick_account":
            if day is None:
                raise Http404
            checklist.tick_account(request.user, account, day)
            messages.success(request, _("Marked as done."))
        else:
            checklist.untick_account(account)
            messages.info(request, _("Not done any more."))
    else:
        raise Http404


@login_required
def expected_edit(request, pk=None):
    from .forms import ExpectedPaymentForm
    from .models import ExpectedPayment
    payment = None
    if pk is not None:
        payment = get_object_or_404(checklist.visible_payments(request.user), pk=pk)
        if not checklist.can_edit(request.user, payment):
            raise Http404
    if request.method == "POST" and "delete" in request.POST and payment is not None:
        payment.delete()
        messages.info(request, _("Deleted."))
        return redirect("checklist")
    form = ExpectedPaymentForm(request.POST or None,
                               instance=payment or ExpectedPayment(created_by=request.user),
                               user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Saved."))
        return redirect("checklist")
    return render(request, "ledger/expected_form.html", {"form": form, "payment": payment})


@login_required
def budgets_view(request):
    """Budgets page: every budget the user sees, with this month's bar."""

    today = timezone.localdate()
    return render(request, "ledger/budgets.html", {
        "statuses": budgets.statuses(request.user, today), "today": today})


@login_required
def budget_edit(request, pk=None):

    from .forms import BudgetForm
    from .models import Budget
    budget = None
    if pk is not None:
        budget = get_object_or_404(budgets.visible(request.user), pk=pk)
        if not budgets.can_edit(request.user, budget):
            raise Http404
    if request.method == "POST" and "delete" in request.POST and budget is not None:
        budget.delete()
        messages.info(request, _("Deleted."))
        return redirect("budgets")
    form = BudgetForm(request.POST or None, instance=budget or Budget(created_by=request.user),
                      user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Saved."))
        return redirect("budgets")
    return render(request, "ledger/budget_form.html", {"form": form, "budget": budget})


def _crypto_holdings(account, today, convert):
    """([(quantity, name)], value in the display currency) of a crypto account:
    its own balance when the account is in a crypto (0.12345 ETH), plus the
    quantity of each instrument bought minus sold there, at the latest price.
    The value is None when a price or a rate is missing."""
    from .models import Price
    holdings, value = [], Decimal("0")
    if account.currency in currencies.crypto_codes():
        bal = account.balance(today)
        if bal:
            holdings.append((bal.normalize(), account.currency))
            worth = convert(bal, account.currency, today)
            value = None if worth is None else (value + worth).quantize(Decimal("0.01"))
    lots = {}
    for t in Trade.objects.filter(account=account, date__lte=today).select_related("instrument"):
        lots.setdefault(t.instrument, Decimal("0"))
        lots[t.instrument] += t.sign * t.quantity
    for inst, qty in sorted(lots.items(), key=lambda kv: kv[0].name):
        if not qty:
            continue
        holdings.append((qty.normalize(), inst.name))
        close = (Price.objects.filter(instrument=inst, date__lte=today).order_by("-date")
                 .values_list("close", flat=True).first())
        worth = None if close is None else convert(
            (qty * close * inst.multiplier).quantize(Decimal("0.01")), inst.currency, today)
        value = None if worth is None or value is None else value + worth
    return holdings, value


def _year_overview(user, today, target, accounts):
    """This year's spending so far, the same months of last year, and this
    year's income, spending and what is left month by month (own + shared
    accounts)."""
    now = reports.year_by_category(user, today.year, target, accounts=accounts, today=today)
    before = reports.year_by_category(user, today.year - 1, target, accounts=accounts)
    n = today.month
    spent, spent_before = sum(now.expenses[:n], Decimal("0")), sum(before.expenses[:n], Decimal("0"))
    earned, earned_before = sum(now.income[:n], Decimal("0")), sum(before.income[:n], Decimal("0"))

    def change(a, b):
        return int(round((a - b) / b * 100)) if b else None

    biggest = max(now.expenses[:n] + now.income[:n] + [Decimal("1")])

    def pct(value):
        return int(value / biggest * 100) if value > 0 else 0

    return {
        "year": today.year, "last_year": today.year - 1,
        "spent": spent, "spent_before": spent_before, "spent_change": change(spent, spent_before),
        "earned": earned, "earned_before": earned_before,
        "earned_change": change(earned, earned_before),
        "last_year_total": before.total_expenses,
        "months": [{"date": date(today.year, i + 1, 1), "key": f"{today.year}-{i + 1:02d}",
                    "value": now.expenses[i], "pct": pct(now.expenses[i]),
                    "income": now.income[i], "income_pct": pct(now.income[i]),
                    "net": now.income[i] - now.expenses[i]}
                   for i in range(n)][::-1],
    }


# Sort orders of the long lists (Transactions, Review): key -> (label, order_by).
def _sorts():
    from django.db.models import Value
    from django.db.models.functions import Abs, Coalesce, Lower, NullIf
    name = Lower(Coalesce(NullIf("description", Value("")), "bank_description"))
    return {
        "new": (_("Newest first"), ("-date", "-id")),
        "old": (_("Oldest first"), ("date", "id")),
        "big": (_("Biggest amount first"), (Abs("amount").desc(), "-date", "-id")),
        "small": (_("Smallest amount first"), (Abs("amount").asc(), "-date", "-id")),
        "name": (_("Description A–Z"), (name.asc(), "-date", "-id")),
    }


PAGE_SIZES = (25, 50, 100, 200)


def _trade_sorts():
    return {
        "new": (_("Newest first"), ("-date", "-id")),
        "old": (_("Oldest first"), ("date", "id")),
        "big": (_("Biggest amount first"), ("-counter_value_eur", "-date")),
        "name": (_("Instrument A–Z"), ("instrument__name", "-date", "-id")),
    }


def _paged(request, qs, key, default_size, default_sort, sorts=None):
    """Sort, cut into pages and remember the rows per page of this list for
    the user. Returns (page, query string without page, options for
    templates/ledger/_pager.html and the filter form)."""
    sorts = sorts or _sorts()
    sort = request.GET.get("sort", "")
    if sort not in sorts:
        sort = default_sort
    qs = qs.order_by(*sorts[sort][1])
    profile = Profile.objects.get(user=request.user)
    saved = profile.page_sizes.get(key, default_size)
    size = _int(request.GET.get("size"), None, 1, 1000)
    if size in PAGE_SIZES:
        if size != saved:
            profile.page_sizes = {**profile.page_sizes, key: size}
            profile.save(update_fields=["page_sizes"])
    else:
        size = saved if saved in PAGE_SIZES else default_size
    page = Paginator(qs, size).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return page, query.urlencode(), {
        "sort": sort, "sorts": [(k, label) for k, (label, _o) in sorts.items()],
        "size": size, "sizes": PAGE_SIZES,
        "keep": [(k, v) for k, values in query.lists() for v in values],
    }


def _visible_account_ids(user):
    """Used by _tx_row.html: a transfer's other account is named only if the
    viewer can see it."""
    return set(Account.objects.visible_to(user).values_list("pk", flat=True))


# Money moved between own accounts: a linked transfer, or a category marked as
# such (Banks › Giroconto). Never income or spending.
TRANSFER_Q = (Q(transfer_peer__isnull=False) | Q(category__is_internal_transfer=True)
              | Q(category__parent__is_internal_transfer=True))


def _filter_type(qs, kind):
    if kind == "out":
        return qs.filter(amount__lt=0).exclude(TRANSFER_Q)
    if kind == "in":
        return qs.filter(amount__gt=0).exclude(TRANSFER_Q)
    if kind == "transfer":
        return qs.filter(TRANSFER_Q)
    return qs


def _safe_next(request, value, default):
    """`value` when it is a path of this site, else `default` (no open redirect)."""
    from django.utils.http import url_has_allowed_host_and_scheme
    if value and value.startswith("/") and url_has_allowed_host_and_scheme(
            value, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return value
    return default


def _usable_account_ids(user):
    """Movements of these accounts can be edited by the user."""
    return set(Account.objects.usable_by(user).values_list("pk", flat=True))


def _category_picker(user):
    """Data for the two-row category picker (templates/ledger/_category_picker.html)."""
    cats = Category.objects.select_related("parent").order_by("parent__name_en", "name_en")
    with_children = set(Category.objects.filter(parent__isnull=False)
                        .values_list("parent_id", flat=True))
    cats = [c for c in cats if c.parent_id or c.pk in with_children]
    data = [{"id": c.pk, "parent": c.parent_id, "name": c.name, "icon": c.display_icon,
             "search": " ".join(filter(None, [c.name_en, c.name_it, c.name_th,
                                              c.parent.name if c.parent else ""])).lower()}
            for c in cats]
    return {"picker_categories": data,
            "picker_recent": [c.pk for c in _top_categories(user, limit=6, primaries=False)]}


def _top_categories(user, limit=8, primaries=True):
    """The categories this user picked most in the last 90 days."""
    since = timezone.localdate() - timedelta(days=90)
    used = Counter(Transaction.objects.filter(created_by=user, date__gte=since,
                                              category__isnull=False)
                   .values_list("category_id", flat=True))
    ids = [cid for cid, _n in used.most_common(limit)]
    cats = {c.pk: c for c in Category.objects.filter(pk__in=ids).select_related("parent")}
    picked = [cats[i] for i in ids if i in cats]
    if primaries and len(picked) < limit:
        extra = Category.objects.filter(parent__isnull=True, counts_as_spending=True) \
            .exclude(pk__in=ids)[:limit - len(picked)]
        picked.extend(extra)
    return picked


@login_required
def quick_add(request):
    # app.js sends this header. It gets "201 Created" when the entry is stored,
    # so the phone can tell a real save apart from e.g. a redirect to login.
    from_script = request.headers.get("X-Requested-With") == "fetch"
    if request.method == "POST":
        form = QuickAddForm(request.POST, user=request.user)
        if form.is_valid():
            data = form.cleaned_data
            try:
                if data["direction"] == "transfer":
                    tx, _in_tx, created = add_transfer(
                        user=request.user, from_account=data["account"],
                        to_account=data["to_account"], date=data["date"],
                        amount=data["amount"], currency=data["currency"],
                        charged_amount=data["charged_amount"],
                        received_amount=data["received_amount"],
                        description=data["description"], client_uuid=data["client_uuid"])
                else:
                    from .forms import who_values
                    spent_by_id, shared = who_values(data.get("who"), data["account"])
                    tx, created = add_transaction(
                        spent_by_id=spent_by_id, shared_expense=shared,
                        user=request.user,
                        account=data["account"],
                        date=data["date"],
                        direction=data["direction"],
                        amount=data["amount"],
                        currency=data["currency"],
                        charged_amount=data["charged_amount"],
                        category=data["category"],
                        description=data["description"],
                        client_uuid=data["client_uuid"],
                    )
            except fx.RateNotFound:
                field = ("received_amount" if data["direction"] == "transfer"
                         and data["currency"] == data["account"].currency else "charged_amount")
                form.add_error(field, _(
                    "No exchange rate available yet: enter the amount charged "
                    "by the bank.") if field == "charged_amount" else _(
                    "No exchange rate available yet: enter the amount received."))
            except transfers.NotAllowed:
                form.add_error("to_account", _("This change is not possible."))
            else:
                if from_script:
                    return JsonResponse({"id": tx.id, "created": created}, status=201)
                if created:
                    messages.success(request, _("Saved."))
                return redirect("add")
    else:
        form = QuickAddForm(user=request.user)
    status = 400 if request.method == "POST" else 200
    accounts = form.fields["account"].queryset
    return render(request, "ledger/add.html", {
        "form": form,
        **_category_picker(request.user),
        "account_currencies": {str(a.pk): a.currency for a in accounts},
        # "Who spent it": the default option names the owner of the account chosen.
        "account_owners": {str(a.pk): _("Account owner (%(name)s)") % {"name": person_name(a.owner)}
                           for a in accounts.select_related("owner")},
        "speech_lang": {"it": "it-IT", "th": "th-TH"}.get(
            Profile.objects.get(user=request.user).language, "en-US"),
    }, status=status)


@login_required
def transactions(request):
    qs = (Transaction.objects.visible_to(request.user)
          .select_related("account", "category", "category__parent",
                          "transfer_peer__account", "spent_by")).prefetch_related("tags")
    f = movement_filters.read(request)
    f["month"] = request.GET.get("month", "").strip()
    qs = movement_filters.apply(qs, f)
    month = _parse_month(f["month"])
    if month:
        qs = qs.filter(date__year=month.year, date__month=month.month)
    else:
        f["month"] = ""
    qs, f["date_from"], f["date_to"] = _date_range(qs, request.GET.get("date_from", ""),
                                                   request.GET.get("date_to", ""))

    page, query, paging = _paged(request, qs, "transactions", 50, "new")
    page.object_list = translate.attach(page.object_list, translation.get_language())
    opts = movement_filters.options(request.user)
    movement_filters.remember(request.user, "transactions", request.GET)
    recent_filters, saved_filters = movement_filters.shortcuts(
        request.user, "transactions", request.GET, opts)
    # A filtered list (a tag, a category…) shows what its movements add up to.
    totals = None
    if any(f.values()):
        if page.paginator.count <= TOTALS_LIMIT:
            target = Profile.objects.get(user=request.user).display_currency
            totals = reports.summarize(request.user, None, None, target, txs=qs.order_by())
            totals.target = target
    return render(request, "ledger/transactions.html", {
        "fo": opts, "page": page, "filters": f, "advanced": movement_filters.advanced(f),
        "totals": totals, "recent_filters": recent_filters, "saved_filters": saved_filters,
        "filters_query": movement_filters.query_of(request.GET), "filters_page": "transactions",
        "filters_saved": any(q == movement_filters.query_of(request.GET) for _l, q, _r in saved_filters),
        "query": query, "paging": paging, "filtered": any(f.values()), "month": month,
        "account": (next((a for a in opts["accounts"] if a.pk == f["account"][0]), None)
                    if len(f["account"]) == 1 else None),
        "visible_ids": _visible_account_ids(request.user),
        "usable_ids": _usable_account_ids(request.user),
        "here": request.get_full_path(),
    })


# Above this many movements a filtered list shows no total (it would be slow).
TOTALS_LIMIT = 5000


def _display_currency(request, profile=None):
    """The currency of the figures. Choosing one on any page (?currency=)
    makes it the user's display currency, so every page follows."""
    profile = profile or Profile.objects.get(user=request.user)
    chosen = request.GET.get("currency", "")
    if chosen in currencies.codes() and chosen != profile.display_currency:
        profile.display_currency = chosen
        profile.save(update_fields=["display_currency"])
    return profile.display_currency


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _date_range(qs, start, end):
    """Filter on an inclusive date range; returns the queryset and the
    cleaned values for the form."""
    start, end = _parse_date(start), _parse_date(end)
    if start:
        qs = qs.filter(date__gte=start)
    if end:
        qs = qs.filter(date__lte=end)
    return qs, start.isoformat() if start else "", end.isoformat() if end else ""


def _staff_only(view):
    """Pages for the admin only."""
    from functools import wraps

    from django.http import Http404

    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_staff:
            raise Http404
        return view(request, *args, **kwargs)
    return wrapper


def _parse_month(value):
    """'2024-03' -> date(2024, 3, 1), or None."""
    try:
        y, m = value.split("-")
        return date(int(y), int(m), 1)
    except (ValueError, AttributeError):
        return None


def _int(value, default, low, high):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return n if low <= n <= high else default


@login_required
def reports_view(request):
    """Spending per category, month by month (like the Inputs Recap)."""
    profile = Profile.objects.get(user=request.user)
    today = timezone.localdate()
    scope = "all" if request.GET.get("scope") == "all" else "mine"
    accounts = reports.report_accounts(request.user, scope)
    span = Transaction.objects.filter(account__in=accounts).aggregate(a=Min("date"), b=Max("date"))
    first_year = span["a"].year if span["a"] else today.year
    last_year = max(span["b"].year if span["b"] else today.year, today.year)
    year = _int(request.GET.get("year"), today.year, first_year, last_year)
    target = _display_currency(request, profile)

    rep = reports.year_by_category(request.user, year, target, accounts=accounts, today=today)
    last_month = today.month if year == today.year else 12
    with_data = [i + 1 for i in range(last_month) if rep.income[i] or rep.expenses[i]]
    # The current month while it has movements; else the latest month that has
    # some (on the 1st the new month is still empty).
    default_month = with_data[-1] if with_data else last_month
    month = _int(request.GET.get("month"), default_month, 1, 12)
    m = month - 1

    # The month panel: each category's money out (spending) and money in
    # (income) of the month, so they add up to the month's totals; a refund
    # or a salary no longer hides the spending of its category.
    lines = rep.lines + [rep.uncategorised]
    spent = sorted((line for line in lines if line.outs[m] > 0), key=lambda l: -l.outs[m])
    earned = sorted((line for line in lines if line.ins[m] > 0), key=lambda l: -l.ins[m])
    biggest = spent[0].outs[m] if spent else Decimal("1")
    month_rows = [{
        "line": line,
        "value": line.outs[m],
        "pct": max(1, int(line.outs[m] / biggest * 100)),
        "share": int(round(line.outs[m] / rep.expenses[m] * 100)) if rep.expenses[m] else 0,
        "average": line.average_out(rep.n_months),
        "slot": charts.slot_of(line.category),
        "children": sorted(((c, c.outs[m]) for c in line.child_lines if c.outs[m]),
                           key=lambda cv: -cv[1]),
    } for line in spent]

    # A category tapped in the month panel filters the Income / Expenses panels.
    cat = request.GET.get("cat", "")
    cat = "none" if cat == "none" else (int(cat) if cat.isdigit() else None)
    selected = None
    open_cat = ""
    if isinstance(cat, int):
        selected = Category.objects.select_related("parent").filter(pk=cat).first()
        if selected is None:
            cat = None
        else:
            open_cat = str(selected.parent_id or selected.pk)
    income_txs, expense_txs = reports.month_movements(accounts, year, month, target, cat)
    shown = PANEL_ROWS
    lang = translation.get_language()
    translate.attach([t for t, _v in income_txs[:shown] + expense_txs[:shown]], lang)

    table = [line for line in rep.lines if any(line.months)]
    for line in table:
        line.slot = charts.slot_of(line.category)
        line.avg = line.average(rep.n_months)
    others = Account.objects.visible_to(request.user).exclude(pk__in=accounts).exists()
    return render(request, "ledger/reports.html", {
        "rep": rep, "year": year, "month": month, "target": target, "scope": scope,
        "month_date": date(year, month, 1),
        "month_key": f"{year}-{month:02d}",
        "months": [{"n": i, "date": date(year, i, 1), "key": f"{year}-{i:02d}",
                    "future": year == today.year and i > today.month}
                   for i in range(1, 13)],
        "open_cat": open_cat,
        "prev_year": year - 1 if year > first_year else None,
        "next_year": year + 1 if year < last_year else None,
        "chart": charts.spending_chart(rep),
        "month_rows": month_rows,
        "earned": [(line, line.ins[m]) for line in earned],
        "month_income": rep.income[m], "month_expenses": rep.expenses[m],
        "month_net": rep.income[m] - rep.expenses[m],
        "table": table,
        "has_uncategorised": any(rep.uncategorised.months),
        "uncategorised_avg": rep.uncategorised.average(rep.n_months),
        "uncategorised_n": sum(rep.uncategorised_count),
        "year_net": rep.total_income - rep.total_expenses,
        "avg_spending": (rep.total_expenses / rep.n_months) if rep.n_months else Decimal("0"),
        "currencies": currencies.codes(), "show_scope": others,
        "cat": "" if cat is None else str(cat), "selected": selected,
        "panels": [("in", income_txs[:shown], max(0, len(income_txs) - shown),
                    sum((v for _t, v in income_txs), Decimal("0"))),
                   ("out", expense_txs[:shown], max(0, len(expense_txs) - shown),
                    sum((v for _t, v in expense_txs), Decimal("0")))],
        "visible_ids": _visible_account_ids(request.user),
        "here": request.get_full_path(),
    })


PANEL_ROWS = 15     # movements shown in each Income / Expenses panel of Reports


RANGES = {"1y": 12, "3y": 36, "5y": 60}


@login_required
def net_worth(request):
    """Net worth today and month by month, like the "Net worth" sheet."""
    profile = Profile.objects.get(user=request.user)
    today = timezone.localdate()
    scope = "all" if request.GET.get("scope") == "all" else "mine"
    target = _display_currency(request, profile)
    span = request.GET.get("range", "all")
    if span not in RANGES:
        span = "all"

    valuer = networth.Valuer(request.user, scope=scope, target=target)
    first = networth.first_date(request.user, scope) or today
    start = first
    if span in RANGES:
        y, m = today.year, today.month - RANGES[span]
        while m < 1:
            m += 12
            y -= 1
        start = max(first, date(y, m, 1))
    series = valuer.monthly(start, today)
    points = [(d, nw.total) for d, nw in series]
    # The goal is always measured today, also while looking at a past month.
    saved_goal = NetWorthGoal.objects.filter(user=request.user).first()
    so_far = goal.measure(saved_goal, valuer, series[-1][1], first) if saved_goal else None
    chart = charts.line_chart(points, goal=so_far.amount if so_far else None)
    road = charts.road_chart(points, so_far) if so_far else None

    picked = _parse_month(request.GET.get("month", ""))
    on_date = today
    if picked and picked <= today:
        on_date = min(networth.month_end(picked.year, picked.month), today)
    now = valuer.at(on_date)

    def previous(months):
        y, m = on_date.year, on_date.month - months
        while m < 1:
            m += 12
            y -= 1
        d = networth.month_end(y, m)
        return valuer.at(d).total if d >= first else None

    prev_month, prev_year = previous(1), previous(12)
    rate = now.rate
    positions = [{
        "p": p,
        "pl": (p.pl * rate).quantize(fx.CENT), "margin": (p.margin * rate).quantize(fx.CENT),
        "value": (p.value * rate).quantize(fx.CENT),
    } for p in now.positions]
    from . import taxes
    work = taxes.work_tax(request.user, on_date.year, until=on_date)
    # What has to be paid during the year (balance of the year before +
    # advances), and the next year's from this year's income so far.
    due = taxes.due_in(request.user, on_date.year, today=on_date)
    due_next = taxes.due_in(request.user, on_date.year + 1, today=on_date)
    to_target = rate

    def t(eur):
        return (eur * to_target).quantize(fx.CENT)
    tax_panel = {
        "work": work, "due": due, "due_next": due_next,
        "due_total": t(due.total) if due else None, "due_paid": t(due.paid) if due else None,
        "due_left": t(due.left) if due else None,
        "due_june": t(due.june) if due else None, "due_nov": t(due.advance_nov) if due else None,
        "due_balance": t(due.balance) if due else None,
        "due_advances": t(due.advance_june + due.advance_nov) if due else None,
        "next_total": t(due_next.total) if due_next else None,
        "capital": -now.tax_total,
        "overnight_day": t(now.overnight_day_eur),
        "overnight_month": t(now.overnight_day_eur * 30),
    }
    # Still to pay this year + next year's (balance of this year's income and
    # the advances it sets) + capital gain tax.
    tax_panel["total"] = ((tax_panel["due_left"] or Decimal("0"))
                          + (tax_panel["next_total"] or Decimal("0")) + tax_panel["capital"])
    return render(request, "ledger/net_worth.html", {
        "taxes": tax_panel,
        "now": now, "on_date": on_date, "is_today": on_date == today, "target": target,
        "scope": scope, "range": span, "chart": chart,
        "goal": saved_goal, "goal_progress": so_far, "road": road,
        "change_month": now.total - prev_month if prev_month is not None else None,
        "change_year": now.total - prev_year if prev_year is not None else None,
        "accounts": [(a, b, (v * rate).quantize(fx.CENT) if v is not None else None)
                     for a, b, v in now.accounts if b],
        "positions": positions,
        "assets": [(a, (v * rate).quantize(fx.CENT)) for a, v in now.assets],
        "currencies": currencies.codes(),
        "show_scope": Account.objects.visible_to(request.user)
        .exclude(pk__in=reports.report_accounts(request.user, "mine")).exists(),
        "can_trade": Account.objects.usable_by(request.user).exists(),
    })


@login_required
def net_worth_goal(request):
    """Set, change or remove the user's own net worth goal."""
    from .forms import NetWorthGoalForm
    saved = NetWorthGoal.objects.filter(user=request.user).first()
    if request.method == "POST" and "delete" in request.POST:
        if saved:
            saved.delete()
            messages.info(request, _("Deleted."))
        return redirect("net_worth")
    form = NetWorthGoalForm(request.POST or None, instance=saved or NetWorthGoal(
        user=request.user,
        currency=Profile.objects.get(user=request.user).display_currency))
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Saved."))
        return redirect("net_worth")
    return render(request, "ledger/net_worth_goal.html", {"form": form, "goal": saved})


@login_required
def fire_view(request):
    """The FIRE simulator (ledger/fire.py). Every user has their own settings;
    "Recalculate" saves them, as the original page did."""
    from . import fire
    from .models import FireSettings
    obj, _ = FireSettings.objects.get_or_create(user=request.user)
    try:
        active = min(max(int(request.GET.get("s") or request.POST.get("s") or 0), 0), 3)
    except ValueError:
        active = 0
    if request.method == "POST":
        if request.POST.get("action") == "reset":
            obj.simulator = {}
        else:
            values = {k: request.POST.get(k, fire.DEFAULTS[k]).strip()[:20] for k in fire.FIELDS}
            # Years outside the range typed now keep their saving, for when the
            # range is widened again.
            savings = dict((obj.simulator or {}).get("_savings") or {})
            for key, value in request.POST.items():
                if key.startswith("sav_") and key[4:].isdigit():
                    amount = fire.number(value)
                    savings[key[4:]] = int(amount) if amount.is_integer() else amount
            values["_savings"] = savings
            obj.simulator = values
        obj.save()
        return redirect(f"{reverse('fire')}?s={active}")
    values = fire.settings_with_defaults(obj.simulator)
    data = fire.page(values, active=active)
    return render(request, "ledger/fire.html",
                  {"v": values, **data, "active": active,
                   "now": fire.today(request.user, data["p"])})


@login_required
def assets_view(request):
    assets = Asset.objects.visible_to(request.user).select_related("owner")
    today = timezone.localdate()
    rows = [{"asset": a, "value": a.value(today),
             "mine": a.owner_id == request.user.id} for a in assets]
    return render(request, "ledger/assets.html", {"rows": rows, "today": today})


@login_required
def asset_edit(request, pk=None):
    asset = None
    if pk is not None:
        asset = get_object_or_404(Asset, pk=pk, owner=request.user)
    form = AssetForm(request.POST or None, instance=asset)
    if request.method == "POST":
        if "delete" in request.POST and asset is not None:
            asset.delete()
            messages.info(request, _("Deleted."))
            return redirect("assets")
        if form.is_valid():
            obj = form.save(commit=False)
            if asset is None:
                obj.owner = request.user
            obj.save()
            messages.success(request, _("Saved."))
            return redirect("assets")
    return render(request, "ledger/asset_form.html", {"form": form, "asset": asset})


@login_required
def trades_view(request):
    """Operations: trades (import from Fineco, add by hand, list), and for the
    admin the instruments, stock splits, reference rates and instrument types."""
    from .forms import SplitForm
    from .models import Instrument, ReferenceRate, Split
    accounts = Account.objects.visible_to(request.user)
    trades = (Trade.objects.filter(account__in=accounts)
              .select_related("instrument", "account"))
    f = {k: request.GET.get(k, "").strip() for k in ("instrument", "status")}
    if f["instrument"].isdigit():
        trades = trades.filter(instrument_id=int(f["instrument"]))
    if f["status"] == "open":
        trades = trades.filter(paired=False)
    elif f["status"] == "closed":
        trades = trades.filter(paired=True)
    post = request.method == "POST"
    action = request.POST.get("action", "") if post else ""
    if action in ("split", "split_delete", "rate", "types") and not request.user.is_staff:
        raise Http404
    importing_file = post and "import" in request.POST
    upload = TradesUploadForm(request.POST if importing_file else None,
                              request.FILES if importing_file else None, user=request.user)
    adding = post and not importing_file and action in ("", "trade")
    form = TradeForm(request.POST if adding else None, user=request.user)
    split_form = SplitForm(request.POST if action == "split" else None, prefix="split")
    if importing_file and upload.is_valid():
        try:
            result = trade_import.import_file(upload.cleaned_data["file"], request.user,
                                              upload.cleaned_data["account"])
        except ParseError as e:
            upload.add_error("file", str(e))
        else:
            messages.success(request, _(
                "Imported %(created)s new trades (%(skipped)s already there); "
                "%(closed)s open trades closed.") % vars(result))
            if result.mismatches:
                for d, name, expected, held in result.mismatches[:5]:
                    messages.warning(request, _(
                        "%(d)s %(name)s: Fineco shows %(e)s lots, the app %(h)s.") % {
                        "d": d, "name": name, "e": expected, "h": held})
            elif result.checked:
                messages.info(request, _(
                    "Positions checked against %(n)s dividend rows: all match.") % {
                    "n": result.checked})
            return redirect("trades")
    if adding and form.is_valid():
        trade = form.save(commit=False)
        trade.counter_value_eur = form.cleaned_data["counter_value_eur"]
        trade.margin_pct = form.cleaned_data["margin_pct"]
        trade.created_by = request.user
        trade.save()
        closed = trading.pair(trade.instrument, trade.account)
        if closed:
            messages.success(request, _("Saved. It closes %(n)s open trade(s).") % {"n": closed})
        else:
            messages.success(request, _("Saved."))
        return redirect("trades")
    if action == "split" and split_form.is_valid():
        split_form.save()
        messages.success(request, _("Split saved: P&L and net worth use it from now on."))
        return redirect(f"{reverse('trades')}#splits")
    if action == "split_delete":
        Split.objects.filter(pk=_int(request.POST.get("pk"), 0, 1, 10**9)).delete()
        messages.info(request, _("Deleted."))
        return redirect(f"{reverse('trades')}#splits")
    if action == "rate":
        cur = request.POST.get("currency", "").strip().upper()
        on = _parse_date(request.POST.get("date", ""))
        try:
            rate = Decimal(request.POST.get("rate", "").replace(",", "."))
        except Exception:
            rate = None
        if len(cur) == 3 and on and rate is not None:
            ReferenceRate.objects.update_or_create(
                currency=cur, date=on, defaults={"rate_pct": rate, "source": "typed"})
            messages.success(request, _("Saved."))
        else:
            messages.error(request, _("Enter a currency, a date and a rate."))
        return redirect(f"{reverse('trades')}#rates")
    if action == "types":
        for inst in Instrument.objects.all():
            value = request.POST.get(f"type_{inst.pk}")
            if value in dict(Instrument.ASSET_CLASS_CHOICES) and value != inst.asset_class:
                inst.asset_class = value
                inst.save(update_fields=["asset_class"])
        messages.success(request, _("Saved."))
        return redirect(f"{reverse('trades')}#instruments")

    page, query, paging = _paged(request, trades, "trades", 50, "new", sorts=_trade_sorts())
    usable = set(Account.objects.usable_by(request.user).values_list("pk", flat=True))
    for t in page.object_list:
        t.editable = t.account_id in usable
    latest = {}
    for r in ReferenceRate.objects.order_by("currency", "-date"):
        latest.setdefault(r.currency, r)
    return render(request, "ledger/trades.html", {
        "page": page, "query": query, "paging": paging, "filters": f,
        "form": form, "upload": upload, "split_form": split_form,
        "instruments": Instrument.objects.all(),
        "splits": Split.objects.select_related("instrument").order_by("-date"),
        "rates": list(latest.values()), "types": Instrument.ASSET_CLASS_CHOICES,
        "today": timezone.localdate(),
    }, status=400 if post else 200)


@login_required
def trade_edit(request, pk):
    """Correct or delete a trade, open or closed. The pairing is undone from
    the trade's day (old or new, the earlier) and done again, first in, first
    out; the realised P&L is worked out from the trades themselves, so it
    follows the correction."""
    trade = get_object_or_404(Trade.objects.select_related("instrument", "account"), pk=pk,
                              account__in=Account.objects.usable_by(request.user))
    before = (trade.instrument, trade.account, trade.date)
    form = TradeForm(request.POST or None, instance=trade, user=request.user)
    if request.method == "POST":
        if "delete" in request.POST:
            with db_transaction.atomic():
                trading.unpair(*before)
                Trade.objects.filter(pk=trade.pk).delete()
                trading.pair(before[0], before[1])
            messages.info(request, _("Deleted."))
            return redirect("trades")
        if form.is_valid():
            obj = form.save(commit=False)
            obj.counter_value_eur = form.cleaned_data["counter_value_eur"]
            obj.margin_pct = form.cleaned_data["margin_pct"]
            with db_transaction.atomic():
                trading.unpair(before[0], before[1], min(before[2], obj.date))
                if (obj.instrument, obj.account) != before[:2]:
                    trading.unpair(obj.instrument, obj.account, obj.date)
                obj.paired, obj.closed_on = False, None
                obj.save()
                if (obj.instrument, obj.account) != before[:2]:
                    trading.pair(before[0], before[1])
                closed = trading.pair(obj.instrument, obj.account)
            if closed:
                messages.success(request, _("Saved. It closes %(n)s open trade(s).") % {"n": closed})
            else:
                messages.success(request, _("Saved."))
            return redirect("trades")
    return render(request, "ledger/trade_form.html", {"form": form, "trade": trade})


@_staff_only
def instrument_edit(request, pk=None):
    from .forms import InstrumentForm
    from .models import Instrument
    inst = get_object_or_404(Instrument, pk=pk) if pk is not None else None
    form = InstrumentForm(request.POST or None, instance=inst)
    if request.method == "POST":
        if "delete" in request.POST and inst is not None:
            if inst.trades.exists():
                messages.error(request, _("It has trades: it cannot be deleted."))
            else:
                inst.delete()
                messages.info(request, _("Deleted."))
                return redirect(f"{reverse('trades')}#instruments")
        elif form.is_valid():
            form.save()
            messages.success(request, _("Saved."))
            return redirect(f"{reverse('trades')}#instruments")
    return render(request, "ledger/instrument_form.html", {"form": form, "inst": inst})


@login_required
@require_POST
def saved_filter(request):
    """Transactions / Review: save the filters on now under a name, or remove
    a saved (or recent) one. Back to the list."""
    from .models import SavedFilter
    page = request.POST.get("page")
    if page not in (SavedFilter.TRANSACTIONS, SavedFilter.REVIEW):
        raise Http404
    back = reverse(page)
    if request.POST.get("action") == "delete":
        SavedFilter.objects.filter(user=request.user, pk=request.POST.get("id")).delete()
        query = request.POST.get("query", "")
    else:
        from django.http import QueryDict
        query = movement_filters.query_of(QueryDict(request.POST.get("query", "")))
        name = request.POST.get("name", "").strip()[:60]
        if query and name:
            SavedFilter.objects.update_or_create(user=request.user, page=page, name=name,
                                                 defaults={"query": query})
            messages.success(request, _("Filters saved."))
    return redirect(back + (f"?{query}" if query else ""))


@login_required
@require_POST
def table_columns(request):
    """Save the columns this person wants in a table (columns.py). Back to it."""
    from django.http import QueryDict

    from . import columns
    table = request.POST.get("table")
    if table not in columns.TABLES:
        raise Http404
    profile = Profile.objects.get(user=request.user)
    if request.POST.get("action") == "reset":
        columns.save(profile, table, None)
    else:
        columns.save(profile, table, set(request.POST.getlist("col")))
    query = QueryDict(request.POST.get("query", "")).urlencode()
    nr = request.POST.get("nr", "")
    return redirect(reverse(columns.page_of(table)) + (f"?{query}" if query else "")
                    + f"#columns-{table}{nr if nr.isdigit() else ''}")


@login_required
def transfers_view(request):
    """Suggested transfers between own accounts: link them or dismiss them."""
    if request.method == "POST":
        visible = Transaction.objects.visible_to(request.user)
        action = request.POST.get("action")
        try:
            if action == "unlink":
                tx = get_object_or_404(visible, pk=request.POST.get("tx"))
                transfers.unlink(request.user, tx)
                messages.info(request, _("Transfer unlinked."))
            elif action == "create_other_side":
                tx = get_object_or_404(visible, pk=request.POST.get("tx"))
                account = get_object_or_404(transfers.other_side_accounts(request.user, tx),
                                            pk=request.POST.get("account"))
                raw = (request.POST.get("amount") or "").strip().replace(",", ".")
                try:
                    amount = Decimal(raw) if raw else None
                except ArithmeticError:
                    amount = None
                if amount is not None and amount <= 0:
                    amount = None
                transfers.create_other_side(request.user, tx, account, amount)
                messages.success(request, _("Linked as a transfer."))
            elif action == "link_sure":
                n = transfers.link_sure(request.user)
                messages.success(request, ngettext(
                    "%(n)s transfer linked.", "%(n)s transfers linked.", n) % {"n": n})
            else:
                out_tx = get_object_or_404(visible, pk=request.POST.get("out"))
                in_tx = get_object_or_404(visible, pk=request.POST.get("in"))
                if action == "link":
                    transfers.link(request.user, out_tx, in_tx)
                    messages.success(request, _("Linked as a transfer."))
                elif action == "dismiss":
                    transfers.dismiss(request.user, out_tx, in_tx)
                    messages.info(request, _("OK, it will not be suggested again."))
        except transfers.NotAllowed:
            messages.error(request, _("This change is not possible."))
        except fx.RateNotFound:
            messages.error(request, _("No exchange rate available yet: enter the amount received."))
        return redirect(_safe_next(request, request.POST.get("next", ""),
                                   reverse("review") + "#transfers"))
    # The transfers are now checked on the Review page (admin).
    return redirect(reverse("review") + "#transfers" if request.user.is_staff else "home")


IMPORTS_SHOWN = 50          # Previous imports listed on the Import page
EMAILS_UNMATCHED_SHOWN = 300
EMAILS_PENDING = "pending_bank_emails"   # session slot of the uploaded emails file


@login_required
def import_emails(request):
    """Bank emails: a file made by scripts/read_bank_emails.py fills in who
    was paid, and the time, of the movements it matches (bank_emails.py).
    Two steps, like a statement: the upload shows what would change (kept on
    the server for an hour, pending.py), "Fill in" saves it, leaving out the
    movements ticked "Leave out"."""
    from . import bank_emails
    if request.method == "POST" and "cancel" in request.POST:
        pending.discard(request, EMAILS_PENDING)
        return redirect("import_emails")
    result = None
    if request.method == "POST":
        confirming = "confirm" in request.POST
        upload = pending.load(request, EMAILS_PENDING) if confirming else request.FILES.get("file")
        if upload is None:
            messages.error(request, _("The file is not here any more: upload it again.")
                           if confirming else _("Choose a file."))
        else:
            try:
                rows = bank_emails.read_file(upload)
            except bank_emails.BadFile as e:
                messages.error(request, str(e))
            else:
                accounts = list(importing.accounts_for_import(request.user))
                if confirming:
                    skip = {int(i) for i in request.POST.getlist("skip") if i.isdigit()}
                    done = bank_emails.apply(accounts, rows, skip=skip,
                                             fill=set(request.POST.getlist("fill")), user=request.user)
                    pending.discard(request, EMAILS_PENDING)
                    messages.success(request, _(
                        "Filled in: %(p)s movements got the payee, %(t)s the time.")
                        % {"p": done.payees, "t": done.times})
                    for gap, n, diff in done.added:
                        days = {"account": gap.account.name, "start": date_format(gap.start, "SHORT_DATE_FORMAT"),
                                "end": date_format(gap.end, "SHORT_DATE_FORMAT"), "n": n}
                        messages.success(request, (_(
                            "%(account)s, %(start)s – %(end)s: %(n)s movements added from the emails, "
                            "and “Not in the emails” for %(diff)s. They are not confirmed: check them on Review.")
                            % {**days, "diff": number_format(diff, 2, force_grouping=True)}) if diff else (_(
                            "%(account)s, %(start)s – %(end)s: %(n)s movements added from the emails. "
                            "They are not confirmed: check them on Review.") % days))
                    return redirect("import_emails")
                pending.keep(request, upload, EMAILS_PENDING)
                result = bank_emails.apply(accounts, rows, save=False)
    return render(request, "ledger/import_emails.html", {
        "result": result,
        "unmatched": result.unmatched[:EMAILS_UNMATCHED_SHOWN] if result else [],
        # A Counter in a template: .items would look up the key "items" (0).
        "other_accounts": sorted(result.other_accounts.items()) if result else [],
        "unmatched_by_month": (sorted(Counter((a.name, e.day.strftime("%Y-%m"))
                                              for a, e in result.unmatched).items())
                               if result else [])})


@login_required
def imports(request):
    """Upload a statement and see the previous imports.

    When the password is missing or the account must be chosen, the file is
    kept on the server for a moment (`pending.py`), so the user does not have
    to select it again."""
    if request.method == "POST" and "start_over" in request.POST:
        pending.discard(request)
        return redirect("imports")

    kept = pending.current(request)
    form = ImportUploadForm(request.POST or None, request.FILES or None, user=request.user)
    if kept:
        form.fields["file"].required = False

    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"] or pending.load(request)
        if upload is None:
            form.add_error("file", _("Choose a file."))
        else:
            try:
                batch = importing.create_preview(
                    user=request.user, uploaded_file=upload,
                    account=form.cleaned_data["account"],
                    parser=form.cleaned_data["parser"],
                    password=form.cleaned_data["password"] or None)
            except importing.NeedsPassword as e:
                kept = pending.keep(request, upload)
                form.fields["file"].required = False
                form.add_error("password", str(e))
            except importing.NeedsAccount as e:
                kept = pending.keep(request, upload)
                form.fields["file"].required = False
                form.add_error("account", str(e))
            except importing.ImportRejected as e:
                pending.discard(request)
                kept = None
                form.add_error("file", str(e))
            else:
                pending.discard(request)
                return redirect("import_detail", pk=batch.pk)

    # Previous imports: the newest 50; ?account= every file of one account
    # (the file count in "What is in the app"), ?all=1 every file.
    batches = (ImportBatch.objects
               .filter(account__in=importing.accounts_for_import(request.user))
               .select_related("account"))
    raw = request.GET.get("account", "")
    only = (importing.accounts_for_import(request.user).filter(pk=int(raw)).first()
            if raw.isdigit() else None)
    if only:
        batches = batches.filter(account=only).order_by("period_start", "created_at")
    total = batches.count()
    if not only and request.GET.get("all") != "1":
        batches = batches[:IMPORTS_SHOWN]
    return render(request, "ledger/imports.html",
                  {"form": form, "batches": batches, "kept": kept, "batches_total": total,
                   "batches_account": only,
                   "coverage": importing.coverage(importing.accounts_for_import(request.user))})


@login_required
def import_detail(request, pk):
    batch = get_object_or_404(ImportBatch, pk=pk,
                              account__in=importing.accounts_for_import(request.user))
    lines = list(batch.lines.select_related("category__parent", "matched"))
    categories = list(Category.objects.specific())

    if request.method == "POST" and "add_times" in request.POST:
        # A statement imported before times were kept: read its file again.
        try:
            n = importing.add_times(batch, request.POST.get("password") or None)
        except importing.NeedsPassword:
            messages.error(request, _("This file is locked: type its password (wrong password?)."))
        except importing.ImportRejected as e:
            messages.error(request, str(e))
        else:
            messages.success(request, ngettext("The time of day was added to %(n)s movement.",
                                               "The time of day was added to %(n)s movements.",
                                               n) % {"n": n})
        return redirect("import_detail", pk=batch.pk)

    if request.method == "POST" and batch.status == ImportBatch.PREVIEW:
        started = any(l.done for l in lines)
        if "cancel" in request.POST and not started:
            batch.file.delete(save=False)
            batch.delete()
            messages.info(request, _("Import cancelled."))
            return redirect("imports")
        if "cancel" in request.POST or "finish" in request.POST:
            # Some lines are in the app already: keep them, leave the rest out.
            left = sum(1 for l in lines if l.waiting)
            importing.finish(batch)
            messages.info(request, _("Import finished: %(n)s lines left out. Upload the same "
                                     "file again to import them later.") % {"n": left})
            return redirect("import_detail", pk=batch.pk)
        by_id = {c.pk: c for c in categories}
        chosen = {}
        for line in lines:
            if f"cat_{line.pk}" in request.POST:
                value = request.POST.get(f"cat_{line.pk}", "")
                chosen[line.pk] = by_id.get(int(value)) if value.isdigit() else None
        if request.POST.get("only", "").isdigit():                  # "Only this" on one row
            only = {int(request.POST["only"])}
        elif "picked" in request.POST:                              # the ticked rows
            only = {int(v) for v in request.POST.getlist("pick") if v.isdigit()}
        else:
            only = None                                             # everything
        if only is not None and not only:
            messages.error(request, _("Tick at least one row to import."))
            return redirect("import_detail", pk=batch.pk)
        result = importing.confirm(batch, user=request.user, categories=chosen,
                                   set_opening=request.POST.get("set_opening") == "1", only=only)
        text = _("Imported: %(created)s new, %(matched)s matched with your entries, "
                 "%(skipped)s already present.") % result
        if result["left"]:
            text += " " + _("%(left)s still to import.") % result
        messages.success(request, text)
        return redirect("import_detail", pk=batch.pk)

    counts = Counter(l.action for l in lines)
    counts["done"] = sum(1 for l in lines if l.done)
    counts["waiting"] = sum(1 for l in lines if l.waiting)
    context = {
        "started": counts["done"] > 0 and batch.status == ImportBatch.PREVIEW,
        "batch": batch,
        "lines": lines,
        "categories": categories,
        "counts": counts,
        "recon": importing.reconciliation(batch) if lines else None,
        "total_in": sum((l.amount for l in lines if l.amount > 0), Decimal("0")),
        "total_out": sum((l.amount for l in lines if l.amount < 0), Decimal("0")),
        "notes": [n for n in batch.notes.splitlines() if n],
        "missing_times": importing.missing_times(batch),
    }
    if batch.status == ImportBatch.CONFIRMED and batch.period_end:
        context["app_closing"] = batch.account.balance(batch.period_end)
    return render(request, "ledger/import_detail.html", context)


@login_required
def profile(request):
    prof = Profile.objects.get(user=request.user)
    if request.method == "POST" and "new_key" in request.POST:
        _obj, raw = widgets.new_key(request.user, request.POST.get("key_name", "").strip())
        keys = request.user.widget_keys.all()
        site = f"{request.scheme}://{request.get_host()}"
        return render(request, "ledger/profile.html", {
            "form": ProfileForm(instance=prof), "keys": keys, "new_key": raw,
            "widget_script": widgets.ready_script(site, raw),
            "status": _app_status(request.user)})
    if request.method == "POST" and "revoke_key" in request.POST:
        request.user.widget_keys.filter(pk=request.POST.get("revoke_key")).delete()
        messages.info(request, _("Key revoked."))
        return redirect("profile")
    form = ProfileForm(request.POST or None, instance=prof)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Saved."))
        return redirect("profile")
    return render(request, "ledger/profile.html",
                  {"form": form, "keys": request.user.widget_keys.all(),
                   "status": _app_status(request.user)})


def _app_status(user):
    """AI use, translations, self-check, errors, storage: for the admin only."""
    if not user.is_staff:
        return None
    from . import status
    return status.everything()


@login_required
def work_taxes(request):
    """Work taxes: the estimate of the year (income month by month, taxable,
    INPS, tax), the movements counted, and the person's settings."""
    from . import taxes
    from .forms import TaxSettingsForm, TaxYearFiguresForm
    from .models import TaxYearFigures
    today = timezone.localdate()
    conf = taxes.settings_for(request.user)
    span = Transaction.objects.filter(account__owner=request.user).aggregate(a=Min("date"))
    first_year = span["a"].year if span["a"] else today.year
    year = _int(request.GET.get("year"), today.year, first_year, today.year + 1)
    figures = TaxYearFigures.objects.filter(user=request.user, year=year).first()
    is_figures = request.POST.get("action") == "figures"
    form = TaxSettingsForm(request.POST if request.method == "POST" and not is_figures else None,
                           instance=conf)
    figures_form = TaxYearFiguresForm(request.POST if is_figures else None, instance=figures,
                                      prefix="fig")
    back = redirect(f"{reverse('work_taxes')}?year={year}")
    if is_figures and figures_form.is_valid():
        obj = figures_form.save(commit=False)
        obj.user, obj.year = request.user, year
        if obj.balance is None and obj.advance_june is None and obj.advance_nov is None:
            if obj.pk:
                obj.delete()                # all empty: back to the estimate
        else:
            obj.save()
        messages.success(request, _("Saved."))
        return back
    if request.method == "POST" and not is_figures and form.is_valid():
        form.save()
        messages.success(request, _("Saved."))
        return back
    est = taxes.work_tax(request.user, year, until=today, force=True)
    due = taxes.due_in(request.user, year, today=today, force=True)
    biggest = max(est.months + [Decimal("1")])
    months = [{"date": date(year, i + 1, 1), "key": f"{year}-{i + 1:02d}", "value": v,
               "pct": int(v / biggest * 100) if v > 0 else 0}
              for i, v in enumerate(est.months) if year < today.year or i < today.month]
    shown = 50
    translate.attach([t for t, _v in est.items[:shown]], translation.get_language())
    return render(request, "ledger/work_taxes.html", {
        "conf": conf, "form": form, "figures_form": figures_form, "est": est, "due": due, "year": year, "months": months,
        "payments": due.payments[:shown],
        "items": est.items[:shown], "more": max(0, len(est.items) - shown),
        "prev_year": year - 1 if year > first_year else None,
        "next_year": year + 1 if year <= today.year else None,
        "is_current": year == today.year,
        "net": est.income - est.total,
        "has_categories": conf.work_categories.exists(),
        "visible_ids": _visible_account_ids(request.user),
        "here": request.get_full_path(),
    })


@login_required
@require_POST
def quick_add_parse(request):
    """The voice / quick text box of the New transaction page."""
    return JsonResponse(voice.understand(request.POST.get("text", "")[:500], request.user))


@login_required
def quick_add_suggest(request):
    """The category of an earlier movement with this description (New
    transaction form: filled in when the user has not chosen one)."""
    from .suggest import category_for
    cat = category_for(request.user, request.GET.get("q", "")[:255])
    return JsonResponse({"category": cat.pk if cat else None,
                         "name": cat.name if cat else ""})


@cache_control(max_age=0, no_cache=True, private=True)
def api_summary(request):
    """Totals for home-screen widgets, opened with a widget key (see widgets.py)."""
    auth = request.headers.get("Authorization", "")
    raw = auth[7:].strip() if auth.lower().startswith("bearer ") else request.GET.get("key", "")
    user = widgets.user_for(raw)
    if user is None:
        return JsonResponse({"error": "invalid key"}, status=401)
    with translation.override(Profile.objects.get(user=user).language):
        return JsonResponse(widgets.summary(user))


@cache_control(max_age=0, no_cache=True)
def service_worker(request):
    # Served from the site root so it can control every page.
    return render(request, "pwa/sw.js", content_type="application/javascript")


def manifest(request):
    return render(request, "pwa/manifest.webmanifest",
                  content_type="application/manifest+json")



# -- Editing movements -------------------------------------------------------

def _editable(user):
    return (Transaction.objects.visible_to(user)
            .filter(account__in=Account.objects.usable_by(user)))


@login_required
def transaction_detail(request, pk):
    """Everything about one movement. Opened in a panel by app.js (?panel=1:
    only the panel's content) or as a page without JavaScript."""
    from .forms import person_name
    tx = get_object_or_404(
        Transaction.objects.visible_to(request.user).select_related(
            "account", "account__owner", "category", "category__parent", "created_by",
            "spent_by", "import_batch", "transfer_peer__account"), pk=pk)
    translate.attach([tx], translation.get_language())
    translate.ensure_shown([tx])
    back = _safe_next(request, request.GET.get("next") or "", reverse("transactions"))
    context = {
        "tx": tx, "back": back,
        "can_edit": tx.account_id in _usable_account_ids(request.user),
        "spender": person_name(tx.spender) if tx.spender else None,
        "spender_set": tx.shared_expense or bool(tx.spent_by_id),
        "owner": person_name(tx.account.owner),
        "creator": person_name(tx.created_by),
        "peer_visible": bool(tx.transfer_peer_id) and tx.transfer_peer.account_id
        in _visible_account_ids(request.user),
    }
    template = ("ledger/_transaction_detail.html" if request.GET.get("panel")
                else "ledger/transaction_detail.html")
    return render(request, template, context)


@login_required
@xframe_options_sameorigin
def transaction_edit(request, pk):
    """Edit a movement. With ?panel=1 it is shown inside the pop-up panel of
    the list (app.js, in a frame): no menus, and after Save or Delete a small
    page tells the list, which closes the panel and refreshes that row."""
    tx = get_object_or_404(_editable(request.user).select_related("account"), pk=pk)
    back = _safe_next(request, request.GET.get("next") or request.POST.get("next") or "",
                      reverse("transactions"))
    in_panel = bool(request.GET.get("panel"))
    if request.method == "POST" and "delete" in request.POST:
        peer = tx.transfer_peer
        if peer:
            transfers.unlink(request.user, tx)
        tx.delete()
        if in_panel:
            return render(request, "ledger/panel_done.html", {"pk": pk, "deleted": True})
        messages.info(request, _("Deleted."))
        return redirect(back)
    from . import cash, suggest
    # Read before the form changes the movement: its bank text / description
    # as it was is what the others share.
    alike = suggest.alike_to_check(tx)
    same = suggest.all_alike(tx)
    account_before = tx.account_id
    form = TransactionEditForm(request.POST or None, instance=tx, user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        others = 0
        # Moved to another account: the others of the old one are not "alike" any more.
        if tx.account_id != account_before:
            pass
        elif same and request.POST.get("unify_alike") == "1":
            # "Make them all the same": confirmed ones too; the tick only for the admin.
            confirm = form.cleaned_data.get("checked") if "checked" in form.fields else None
            others = suggest.unify(tx, same, confirm)
        elif alike and request.POST.get("apply_alike") == "1":
            others = suggest.apply_to_alike(tx, alike)
        if in_panel:
            return render(request, "ledger/panel_done.html",
                          {"pk": pk, "deleted": False, "others": others})
        if others:
            messages.success(request, ngettext(
                "Saved, and %(n)s other movement updated.",
                "Saved, and %(n)s other movements updated.", others) % {"n": others})
        else:
            messages.success(request, _("Saved."))
        return redirect(back)
    like = suggest.like_before(request.user, [tx]).get(tx.pk)
    # "Show all": every earlier one, not only the newest MAX_EARLIER.
    show_all = request.GET.get("earlier") == "all"
    if like and show_all and like.total > len(like.earlier):
        like.earlier = suggest.all_earlier(request.user, tx, like.other_account)
    earlier_ids = [e[0] for e in like.earlier] if like else []
    all_query = request.GET.copy()
    all_query["earlier"] = "all"
    came_from = request.GET.get("from", "")
    return render(request, "ledger/transaction_edit.html", {
        **_category_picker(request.user),
        "form": form, "tx": _with_bank_text(tx), "next": back,
        "tag_names": list(tags_visible(request.user).annotate(n=Count("transactions"))
                          .order_by("-n", "name").values_list("name", flat=True)),
        "like": like,
        "earlier_all_url": f"{request.path}?{all_query.urlencode()}#earlier",
        "alike": len(alike),
        "same": len(same),
        # The earlier ones open: on their edit page when they may be changed
        # (in the panel too), else on their details page.
        "earlier_editable": set(_editable(request.user).filter(pk__in=earlier_ids)
                                .values_list("pk", flat=True)),
        # Opened from another movement's list of earlier ones: a way back to it.
        "came_from": int(came_from) if came_from.isdigit() else None,
        "imported": bool(tx.import_batch_id or tx.fingerprint or tx.source),
        # Never name an account the viewer cannot see (e.g. a hidden one).
        "peer_visible": bool(tx.transfer_peer_id) and tx.transfer_peer.account_id
        in _visible_account_ids(request.user),
        # Linking by hand to the other leg of a transfer.
        "link_options": transfers.manual_options(request.user, tx),
        # ...or creating it, when it is not in the app (e.g. cash from an ATM).
        "other_side_accounts": ([] if tx.transfer_peer_id
                                else transfers.other_side_accounts(request.user, tx)),
        # An ATM withdrawal: the cash wallet in that currency is chosen already.
        "other_side_default": (cash.wallets(request.user).filter(currency=cash._cash_currency(tx))
                               .exclude(pk=tx.account_id).values_list("pk", flat=True).first()
                               if cash.is_atm(tx) else None),
        "link_days": transfers.MANUAL_DAYS,
        "in_panel": in_panel,
    }, status=400 if request.method == "POST" else 200)


# -- Review: check every movement against the Excel (admin only) -------------

def _uncategorised_alike(user, transactions):
    """{movement id: how many uncategorised movements on its account (itself
    included) have the same bank text}, for "Use for all"."""
    from . import suggest
    wanted = {}
    for t in transactions:
        wanted.setdefault((t.account_id, suggest.match_key(t.bank_description, t.description, t.payee)),
                          []).append(t.pk)
    counts = {}
    rows = (Transaction.objects.visible_to(user)
            .filter(category__isnull=True, account_id__in={a for a, _k in wanted})
            .values_list("account_id", "bank_description", "description", "payee"))
    for acct, bank, desc, payee in rows:
        key = (acct, suggest.match_key(bank, desc, payee))
        if key in wanted:
            counts[key] = counts.get(key, 0) + 1
    return {pk: counts.get(key, 0) for key, pks in wanted.items() for pk in pks}


def _with_bank_text(tx):
    """The movement with its texts translated; its bank text is asked for
    now (in the background) if it has no translation yet."""
    translate.attach([tx], translation.get_language())
    translate.ensure_shown([tx])
    return tx


def _set_category(request, qs):
    """Review: give the ticked movements one category, or none (the bar
    under the table). Only movements of this list that the user may change; a linked
    transfer keeps its link. A description typed by hand is never touched.
    Returns how many changed (None: nothing ticked or no category chosen);
    the message is _bulk_apply's."""
    ids = [int(i) for i in request.POST.getlist("pick") if i.isdigit()]
    every = request.POST.get("all_matching") == "1"      # every movement of the filtered list
    raw = request.POST.get("bulk_category", "")
    category = Category.objects.specific().filter(pk=int(raw)).first() if raw.isdigit() else None
    # "none": take the category away, back to uncategorised.
    if (not ids and not every) or (category is None and raw != "none"):
        return None
    usable = Account.objects.usable_by(request.user)
    if request.user.is_staff:
        usable = Account.objects.visible_to(request.user)
    targets = (qs if every else qs.filter(pk__in=ids)).filter(account__in=usable).exclude(
        category=category)
    n = 0
    for tx in targets:                   # one by one: the signals keep caches and balances right
        tx.category = category
        tx.save(update_fields=["category"])
        n += 1
    return n


def _set_confirmed(request, qs, confirmed):
    """Review: confirm the ticked movements (or all matching the filters), or
    put them back to "to check", e.g. to check a bank again from the start."""
    ids = [int(i) for i in request.POST.getlist("pick") if i.isdigit()]
    every = request.POST.get("all_matching") == "1"
    if not ids and not every:
        messages.warning(request, _("Tick some movements first."))
        return
    usable = Account.objects.usable_by(request.user)
    if request.user.is_staff:
        usable = Account.objects.visible_to(request.user)
    targets = (qs if every else qs.filter(pk__in=ids)).filter(account__in=usable,
                                                              confirmed=not confirmed)
    n = Transaction.objects.filter(pk__in=targets.values("pk")).update(
        confirmed=confirmed, confirmed_at=timezone.now() if confirmed else None)
    transfers.movements_changed()
    if confirmed:
        messages.success(request, _("%(n)s movements confirmed.") % {"n": n})
    else:
        messages.success(request, ngettext("%(n)s movement is to check again.",
                                           "%(n)s movements are to check again.", n) % {"n": n})


def _set_who(request, qs):
    """Review: say who spent the ticked movements (or all matching the
    filters): the account owner, a person, or shared (the bar under the table).
    The owner is stored as empty, as on the edit page (forms.who_values).
    Returns how many changed, like _set_category."""
    from .forms import who_values
    ids = [int(i) for i in request.POST.getlist("pick") if i.isdigit()]
    every = request.POST.get("all_matching") == "1"
    who = request.POST.get("bulk_who", "")
    valid = {"owner", "shared"} | {v for v, _l in who_choices() if v}
    if (not ids and not every) or who not in valid:
        return None
    usable = Account.objects.usable_by(request.user)
    if request.user.is_staff:
        usable = Account.objects.visible_to(request.user)
    targets = (qs if every else qs.filter(pk__in=ids)).filter(account__in=usable)
    n = 0
    for tx in targets.select_related("account"):      # one by one: the signals keep caches right
        spent_by_id, shared = who_values(who, tx.account)
        if (tx.spent_by_id, tx.shared_expense) == (spent_by_id, shared):
            continue
        tx.spent_by_id, tx.shared_expense = spent_by_id, shared
        tx.save(update_fields=["spent_by", "shared_expense"])
        n += 1
    return n


def _add_tag(request, qs):
    """Review: give the ticked movements (or all matching the filters) a tag,
    new or existing (the bar under the table). Returns how many got it, like
    _set_category."""
    from . import tags
    ids = [int(i) for i in request.POST.getlist("pick") if i.isdigit()]
    every = request.POST.get("all_matching") == "1"
    name = tags.clean_name(request.POST.get("bulk_tag"))
    if (not ids and not every) or not name:
        return None
    usable = Account.objects.usable_by(request.user)
    if request.user.is_staff:
        usable = Account.objects.visible_to(request.user)
    tag = tags.get_or_create(name, request.user)
    targets = (qs if every else qs.filter(pk__in=ids)).filter(account__in=usable)
    n = tags.add(tag, targets.order_by())
    return n


def _bulk_apply(request, qs):
    """Review: the one Apply button of the bar under the table. Whatever was
    chosen (a category, who spent it, a tag; any of them) goes to the ticked
    movements, or all matching the filters, and one message says what changed."""
    if not request.POST.getlist("pick") and request.POST.get("all_matching") != "1":
        messages.warning(request, _("Tick some movements first."))
        return
    done = []
    if request.POST.get("bulk_category"):
        n = _set_category(request, qs)
        if n is not None:
            done.append(ngettext("category of %(n)s movement", "category of %(n)s movements",
                                 n) % {"n": n})
    if request.POST.get("bulk_who"):
        n = _set_who(request, qs)
        if n is not None:
            done.append(ngettext("who spent %(n)s movement", "who spent %(n)s movements",
                                 n) % {"n": n})
    if (request.POST.get("bulk_tag") or "").strip():
        n = _add_tag(request, qs)
        if n is not None:
            done.append(ngettext("tag on %(n)s movement", "tag on %(n)s movements",
                                 n) % {"n": n})
    if not done:
        messages.warning(request, _("Choose a category, who spent it or a tag."))
        return
    messages.success(request, _("Changed: %(what)s.") % {"what": ", ".join(done)})


def _ai_guesses(request, qs):
    """Review: the AI's categories (guess.py). "Use" one, "Use all" of the
    page, or "Ask the AI" for the uncategorised movements of the list (in the
    background: the page does not wait)."""
    from . import ai, guess
    from .models import CategoryGuess
    if "ask_ai" in request.POST:
        if not ai.enabled():
            return
        todo = list(guess.waiting(qs).order_by("-date", "-id")[:guess.MAX_PER_RUN])
        guess.make_later(todo)
        messages.info(request, ngettext(
            "The AI is reading %(n)s movement: its suggestions appear here in a minute or two.",
            "The AI is reading %(n)s movements: their suggestions appear here in a minute or two.",
            len(todo)) % {"n": len(todo)})
        return
    if "use_guess" in request.POST:
        ids = [request.POST["use_guess"]]
    else:
        ids = request.POST.get("ids_guess", "").split(",")
    ids = [int(i) for i in ids if i.strip().isdigit()]
    usable = _usable_account_ids(request.user)
    rows = (CategoryGuess.objects.filter(transaction__in=qs.filter(pk__in=ids, category__isnull=True,
                                                                  account_id__in=usable))
            .select_related("transaction"))
    changed = sum(guess.use(g) for g in rows)
    messages.success(request, ngettext("%(n)s movement updated.", "%(n)s movements updated.",
                                       changed) % {"n": changed})


def _use_like_before(request):
    """Review: "Use" (one movement) or "Use for all" (every uncategorised
    movement of that account with the same bank text) on a suggestion."""
    from . import suggest
    raw = request.POST.get("use_like") or request.POST.get("use_like_all") or ""
    pk, _sep, n = raw.partition(":")
    if not (pk.isdigit() and n.isdigit()):
        return
    tx = Transaction.objects.visible_to(request.user).filter(pk=int(pk)).first()
    like = suggest.like_before(request.user, [tx]).get(tx.pk) if tx else None
    if like is None or int(n) >= len(like.choices):
        messages.warning(request, _("That suggestion is not there any more."))
        return
    choice = like.choices[int(n)]
    targets = [tx]
    if "use_like_all" in request.POST:
        key = suggest.match_key(tx.bank_description, tx.description, tx.payee)
        targets = [t for t in Transaction.objects.visible_to(request.user)
                   .filter(account_id=tx.account_id, category__isnull=True)
                   if suggest.match_key(t.bank_description, t.description, t.payee) == key]
        if tx not in targets:
            targets.append(tx)
    changed = sum(suggest.apply_choice(t, choice) for t in targets)
    messages.success(request, ngettext("%(n)s movement updated.", "%(n)s movements updated.",
                                       changed) % {"n": changed})


@_staff_only
def review(request):
    """The Review list: every movement with its confirmed mark and the
    filters of Transactions. POSTs: confirm / unconfirm, bulk category, who
    spent it and tags, "Like before" and AI suggestions, transfer links,
    bank document checks; each goes back to the same filtered list."""
    qs = (Transaction.objects.visible_to(request.user)
          .select_related("account__owner", "category", "category__parent", "transfer_peer__account",
                        "spent_by")).prefetch_related("tags")
    f = movement_filters.read(request)
    f["status"] = request.GET.get("status", "").strip()
    qs = movement_filters.apply(qs, f)
    if f["status"] == "todo":
        qs = qs.filter(confirmed=False)
    elif f["status"] == "done":
        qs = qs.filter(confirmed=True)
    else:
        f["status"] = ""
    qs, f["date_from"], f["date_to"] = _date_range(qs, request.GET.get("date_from", ""),
                                                   request.GET.get("date_to", ""))

    # Reviewing a bank document: only the movements of its account and period
    # (found in the file, different, or not in it), each marked.
    from . import doc_check
    doc, check = None, {}
    if request.GET.get("doc", "").isdigit():
        doc = get_object_or_404(_documents_of(request.user).select_related("account"),
                                pk=int(request.GET["doc"]))
        if not doc.check_result or (doc.check_result.get("ok")
                                    and "matched_ids" not in doc.check_result):
            doc_check.check_and_save(doc, request.user)       # never checked, or by an older version
        check = doc.check_result
        if check.get("ok"):
            qs = qs.filter(pk__in=doc_check.row_ids(check))
        else:
            qs = qs.none()

    if (request.method == "POST" and "confirm_doc" in request.POST and doc and check.get("ok")
            and not check.get("other_account")):
        # Only the movements still as they were at the check: one edited since
        # (amount, date) is not proven by the file any more.
        state = check.get("matched_state") or {}
        same, changed = [], 0
        for t in qs.filter(pk__in=check["matched_ids"], confirmed=False):
            if state.get(str(t.pk)) == doc_check.state_of(t):
                same.append(t.pk)
            else:
                changed += 1
        n = Transaction.objects.filter(pk__in=same).update(confirmed=True,
                                                          confirmed_at=timezone.now())
        transfers.movements_changed()
        messages.success(request, _("%(n)s movements confirmed.") % {"n": n})
        if changed:
            messages.warning(request, _("%(n)s changed since the check and were not confirmed: "
                                        "press Check again.") % {"n": changed})
        return redirect(f"{reverse('review')}?{request.GET.urlencode()}")

    if request.method == "POST" and ("use_like" in request.POST or "use_like_all" in request.POST):
        _use_like_before(request)
        return redirect(f"{reverse('review')}?{request.GET.urlencode()}")

    if request.method == "POST" and ({"use_guess", "use_guess_all", "ask_ai"} & set(request.POST)):
        _ai_guesses(request, qs)
        return redirect(f"{reverse('review')}?{request.GET.urlencode()}")

    if request.method == "POST" and ("unconfirm" in request.POST or "confirm_picked" in request.POST):
        _set_confirmed(request, qs, "confirm_picked" in request.POST)
        return redirect(f"{reverse('review')}?{request.GET.urlencode()}")

    if request.method == "POST" and "bulk_apply" in request.POST:
        _bulk_apply(request, qs)
        return redirect(f"{reverse('review')}?{request.GET.urlencode()}")

    if request.method == "POST" and "confirm_page" in request.POST:
        ids = [int(i) for i in request.POST.getlist("ids") if i.isdigit()]
        n = qs.filter(pk__in=ids, confirmed=False).update(confirmed=True,
                                                          confirmed_at=timezone.now())
        transfers.movements_changed()
        messages.success(request, _("%(n)s movements confirmed.") % {"n": n})
        return redirect(f"{reverse('review')}?{request.GET.urlencode()}")

    counts = {"all": qs.count(), "done": qs.filter(confirmed=True).count()}
    categories = list(Category.objects.specific())
    page, query, paging = _paged(request, qs, "review", 100, "old")
    page.object_list = translate.attach(page.object_list, translation.get_language())
    translate.ensure_shown(page.object_list)
    # The account balance after each row: all movements, and only the confirmed ones.
    from . import balances
    after = balances.running(page.object_list)
    for t in page.object_list:
        t.balance_all, t.balance_checked = after.get(t.pk, (None, None))
        t.who = person_name(t.spender)                  # "" = shared
    doc_info = None
    if doc is not None:
        doc_info = _doc_review_info(doc, check, qs, page.object_list)
    # "Like before": choices from earlier movements with the same bank text,
    # for the uncategorised rows of this page (nothing changes until Use).
    from . import suggest
    likes = suggest.like_before(request.user, [t for t in page.object_list if not t.category_id])
    if likes:
        alike = _uncategorised_alike(request.user, [t for t in page.object_list if t.pk in likes])
        for t in page.object_list:
            t.like = likes.get(t.pk)
            if t.like:
                t.like.alike = alike.get(t.pk, 0)
    # The AI's categories for the other uncategorised rows (guess.py).
    from . import ai, guess
    from .models import CategoryGuess
    open_rows = [t for t in page.object_list if not t.category_id and not getattr(t, "like", None)]
    guesses = {g.transaction_id: g for g in CategoryGuess.objects.filter(
        transaction__in=open_rows, category__isnull=False).select_related("category__parent")}
    for t in page.object_list:
        t.ai_guess = guesses.get(t.pk) if not t.category_id else None
    ai_on = ai.enabled()
    ai_waiting = guess.waiting(qs).count() if ai_on else 0
    candidates, candidates_total = ([], 0) if doc is not None         else transfers.cached_candidates(request.user, 30)      # not shown with a file
    opts = movement_filters.options(request.user)
    movement_filters.remember(request.user, "review", request.GET)
    recent_filters, saved_filters = movement_filters.shortcuts(request.user, "review",
                                                                request.GET, opts)
    return render(request, "ledger/review.html", {
        "page": page, "filters": f, "counts": counts, "query": query, "paging": paging,
        "ai_on": ai_on, "ai_waiting": ai_waiting, "ai_on_page": len(guesses),
        "ai_ids": ",".join(str(pk) for pk in guesses),
        "categories": categories, "tag_names": list(Tag.objects.values_list("name", flat=True)),
        "who_options": [("owner", _("Account owner"))] + who_choices()[1:],
        "candidates": candidates, "more_candidates": max(0, candidates_total - 30),
        "sure_candidates": transfers.sure_count(request.user) if candidates else 0,
        "candidates_total": candidates_total,
        "fo": opts, "advanced": movement_filters.advanced(f),
        "recent_filters": recent_filters, "saved_filters": saved_filters,
        "filters_query": movement_filters.query_of(request.GET), "filters_page": "review",
        "filters_saved": any(q == movement_filters.query_of(request.GET) for _l, q, _r in saved_filters),
        "accounts": Account.objects.visible_to(request.user).order_by("name"),
        "doc_groups": _document_groups(request.user),
        "doc_kinds": BankDocument.KIND_CHOICES,
        "doc": doc, "doc_info": doc_info,
    })


def _doc_review_info(doc, check, qs, rows):
    """What the Review page shows about a bank document, and the mark on
    each row of the page: in the file, other amount in the file, not in it."""
    from datetime import date as _date, datetime
    if not check.get("ok"):
        return {"ok": False, "reason": check.get("reason", "format")}
    matched = set(check["matched_ids"])
    different = {d["id"]: d for d in check["different"]}
    for t in rows:
        if t.pk in matched:
            t.in_file = "yes"
        elif t.pk in different:
            t.in_file = "diff"
            t.file_amount = Decimal(different[t.pk]["amount"])
        else:
            t.in_file = "no"
    missing = [{"date": _date.fromisoformat(m["date"]), "amount": Decimal(m["amount"]),
                "description": m["description"]} for m in check["missing_lines"]]
    balances = []
    for key, label in (("opening", _("Opening balance")), ("closing", _("Closing balance"))):
        if check.get(key):
            f_, a_ = (Decimal(v) for v in check[key])
            balances.append({"label": label, "file": f_, "app": a_, "same": f_ == a_})
    return {
        "ok": True, "check": check,
        "start": _date.fromisoformat(check["start"]), "end": _date.fromisoformat(check["end"]),
        "found": len(matched),
        "to_confirm": qs.filter(pk__in=matched, confirmed=False).count(),
        "open": qs.filter(confirmed=False).count(),
        "missing": missing, "balances": balances,
        "checked_at": datetime.fromisoformat(check["at"]),
    }


# -- Bank documents (last section of Review) ----------------------------------

def _documents_of(user):
    return BankDocument.objects.filter(account__in=Account.objects.visible_to(user))


def _document_groups(user):
    """Bank documents per account, newest period first, each with the link
    to its movements in the app and how many of its rows are confirmed
    (all of them = the document is reviewed)."""
    from . import doc_check
    groups = {}
    docs = list(_documents_of(user).select_related("account"))
    confirmed = set(Transaction.objects.filter(account__in={d.account_id for d in docs},
                                               confirmed=True).values_list("pk", flat=True))
    for d in docs:
        # a file of another account (IBAN) proves nothing about this one
        ids = set() if d.check_result.get("other_account") else set(doc_check.row_ids(d.check_result))
        d.rows_total = len(ids)
        d.rows_confirmed = len(ids & confirmed)
        d.reviewed = bool(ids) and d.rows_confirmed == d.rows_total
        if d.period_start and d.period_end and not (d.check_result.get("ok") is True):
            d.movements_url = (f"{reverse('review')}?account={d.account_id}"
                               f"&date_from={d.period_start:%Y-%m-%d}"
                               f"&date_to={d.period_end:%Y-%m-%d}")
        groups.setdefault(d.account, []).append(d)
    return sorted(groups.items(), key=lambda g: g[0].name.lower())


@_staff_only
@require_POST
def document_upload(request):
    from . import documents
    account = get_object_or_404(Account.objects.visible_to(request.user),
                                pk=int(request.POST.get("account") or 0)
                                if (request.POST.get("account") or "0").isdigit() else 0)
    kind = request.POST.get("kind", "")
    if kind not in dict(BankDocument.KIND_CHOICES):
        kind = ""
    files = request.FILES.getlist("files")
    if not files:
        messages.error(request, _("Choose at least one file."))
    added = same = 0
    for f in files:
        try:
            _doc, created = documents.store(account, f, request.user, kind)
        except documents.Refused as e:
            why = (_("only PDF, CSV, Excel, OFX, QIF, text or images") if str(e) == "type"
                   else _("bigger than 20 MB"))
            messages.error(request, _("%(name)s not kept: %(why)s") % {"name": f.name, "why": why})
            continue
        added += created
        same += not created
    if added:
        messages.success(request, _("%(n)s documents added.") % {"n": added})
    if same:
        messages.info(request, _("%(n)s already there.") % {"n": same})
    return redirect(f"{reverse('review')}#documents")


@_staff_only
def document_open(request, pk):
    import mimetypes

    from django.http import FileResponse
    doc = get_object_or_404(_documents_of(request.user), pk=pk)
    ctype = mimetypes.guess_type(doc.filename)[0] or "application/octet-stream"
    inline = ctype in ("application/pdf", "image/png", "image/jpeg", "text/plain", "text/csv")
    if ctype in ("text/plain", "text/csv"):
        ctype += "; charset=utf-8"
    resp = FileResponse(doc.file.open("rb"), content_type=ctype, as_attachment=not inline,
                        filename=doc.filename)
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, max-age=3600"
    return resp


@_staff_only
def document_check(request, pk):
    """Compare the file with the movements in the app again (read-only) and
    open Review on that document. A protected PDF gets its password from the
    form: used for this check only, never stored or logged."""
    from . import doc_check
    doc = get_object_or_404(_documents_of(request.user).select_related("account"), pk=pk)
    password = request.POST.get("password") or None if request.method == "POST" else None
    res = doc_check.check_and_save(doc, request.user, password)
    if password and res.reason == "password":
        messages.error(request, _("Wrong password: the file could not be opened."))
    return redirect(f"{reverse('review')}?doc={doc.pk}")


@_staff_only
@require_POST
def document_import(request, pk):
    """Send the stored file to the normal Import preview: duplicates and
    hand-added movements are matched there, nothing is saved before Confirm."""
    from django.core.files import File
    doc = get_object_or_404(_documents_of(request.user).select_related("account"), pk=pk)
    try:
        with doc.file.open("rb") as fh:
            batch = importing.create_preview(user=request.user,
                                             uploaded_file=File(fh, name=doc.filename),
                                             account=doc.account,
                                             password=request.POST.get("password") or None)
    except importing.ImportRejected as e:
        messages.error(request, str(e))
        return redirect(f"{reverse('review')}?doc={doc.pk}")
    return redirect("import_detail", pk=batch.pk)


@_staff_only
@require_POST
def document_delete(request, pk):
    from . import documents
    doc = get_object_or_404(_documents_of(request.user), pk=pk)
    name = doc.filename
    documents.delete(doc)
    messages.success(request, _("%(name)s deleted.") % {"name": name})
    return redirect(f"{reverse('review')}#documents")


@_staff_only
@require_POST
def review_toggle(request, pk):
    tx = get_object_or_404(Transaction.objects.visible_to(request.user), pk=pk)
    tx.confirmed = request.POST.get("confirmed") == "1"
    tx.confirmed_at = timezone.now() if tx.confirmed else None
    tx.save(update_fields=["confirmed", "confirmed_at"])
    return JsonResponse({"id": tx.pk, "confirmed": tx.confirmed})


# -- Accounts: look, order, visibility; the admin manages them all -----------

def _account_editable(user, account):
    return account.owner_id == user.id or user.is_staff


@login_required
def accounts_view(request):
    rows = [{"a": a, "edit": _account_editable(request.user, a),
             "balance": a.balance(timezone.localdate())}
            for a in Account.objects.visible_to(request.user).select_related("owner")]
    return render(request, "ledger/accounts.html", {"rows": rows})


@login_required
def account_edit(request, pk=None):
    account = None
    if pk is not None:
        account = get_object_or_404(Account.objects.visible_to(request.user), pk=pk)
        if not _account_editable(request.user, account):
            raise Http404
    elif not request.user.is_staff:
        raise Http404
    is_wallet = account is not None and account.kind == Account.CASH
    if is_wallet and request.method == "POST" and ("count_cash" in request.POST
                                                   or "move_atm" in request.POST):
        _wallet_action(request, account)
        return redirect("account_edit", pk=account.pk)
    form = AccountForm(request.POST or None, request.FILES or None, instance=account,
                       user=request.user)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        if account is None and not obj.owner_id:
            obj.owner = request.user
        obj.save()
        messages.success(request, _("Saved."))
        return redirect("accounts")
    wallet = None
    if is_wallet:
        from . import cash
        today = timezone.localdate()
        wallet = {"balance": account.balance(today), "today": today,
                  "waiting": cash.waiting(request.user, account),
                  "last_count": account.transactions.filter(category=cash.not_tracked_category())
                  .order_by("-date", "-id").first()}
        wallet["waiting_total"] = -sum((t.amount for t in wallet["waiting"]
                                        if t.account.currency == account.currency), Decimal("0"))
    return render(request, "ledger/account_form.html",
                  {"form": form, "account": account, "wallet": wallet},
                  status=400 if request.method == "POST" else 200)


def _wallet_action(request, account):
    """A cash wallet's page: count the cash, or move the ATM withdrawals in."""
    from datetime import date as _date
    from decimal import InvalidOperation

    from . import cash
    if "move_atm" in request.POST:
        n = cash.move_all(request.user, account)
        messages.success(request, ngettext(
            "%(n)s withdrawal moved into the wallet.",
            "%(n)s withdrawals moved into the wallet.", n) % {"n": n})
        return
    try:
        counted = Decimal(request.POST.get("counted", "").replace(",", "").strip())
        on_date = _date.fromisoformat(request.POST.get("date", ""))             if request.POST.get("date") else timezone.localdate()
    except (InvalidOperation, ValueError):
        messages.error(request, _("Type the amount you counted, e.g. 3500."))
        return
    if not counted.is_finite() or counted < 0 or on_date < account.opening_date:
        messages.error(request, _("Type the amount you counted, e.g. 3500."))
        return
    tx = cash.count(request.user, account, counted, on_date)
    if tx is None:
        messages.success(request, _("Exactly what the app expected: nothing to add."))
    elif tx.amount < 0:
        messages.success(request, _("%(n)s %(c)s spent without a note: added as Cash › Not "
                                    "tracked.") % {"n": f"{-tx.amount:,.2f}", "c": account.currency})
    else:
        messages.success(request, _("%(n)s %(c)s more than expected: added as Cash › Not "
                                    "tracked.") % {"n": f"{tx.amount:,.2f}", "c": account.currency})


@login_required
def account_logo(request, pk):
    from django.http import FileResponse
    account = get_object_or_404(Account.objects.visible_to(request.user), pk=pk)
    if not account.logo:
        raise Http404
    try:
        fh = account.logo.open("rb")
    except FileNotFoundError:          # the file is gone (e.g. a database copied without media)
        raise Http404
    resp = FileResponse(fh, content_type="image/png")
    resp["Cache-Control"] = "private, max-age=86400"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


# -- Fee rules per bank / broker (admin only) --------------------------------

@_staff_only
def fees_view(request):
    """Bank commissions and overnight rules per account. Reference rates and
    instrument types are on the Operations page."""
    from .models import OvernightRule
    accounts = Account.objects.visible_to(request.user).filter(is_active=True)
    rules = {f.account_id: f for f in FeeRule.objects.filter(account__in=accounts)}
    counts = {}
    for r in OvernightRule.objects.filter(account__in=accounts):
        counts[r.account_id] = counts.get(r.account_id, 0) + 1
    return render(request, "ledger/fees.html", {
        "rows": [(a, rules.get(a.pk), counts.get(a.pk, 0)) for a in accounts]})


@_staff_only
def fee_edit(request, account_pk):
    from . import overnight
    from .forms import OvernightRuleFormSet
    account = get_object_or_404(Account.objects.visible_to(request.user), pk=account_pk)
    rule = FeeRule.objects.filter(account=account).first() or FeeRule(account=account)
    if request.method == "POST" and request.POST.get("action") == "fineco":
        overnight.load_fineco(account)
        messages.success(request, _("Fineco overnight rules loaded."))
        return redirect("fee_edit", account_pk=account.pk)
    form = FeeRuleForm(request.POST or None, instance=rule)
    rules = OvernightRuleFormSet(request.POST or None, instance=account, prefix="rules")
    if request.method == "POST" and form.is_valid() and rules.is_valid():
        form.save()
        rules.save()
        messages.success(request, _("Saved."))
        return redirect("fees")
    return render(request, "ledger/fee_form.html",
                  {"form": form, "rules": rules, "account": account},
                  status=400 if request.method == "POST" else 200)


# -- Categories (admin) -------------------------------------------------------------

def _fill_category_names(cat):
    """Names left empty: translated by the AI (when set), else shown in English."""
    from . import ai, languages
    if not ai.enabled():
        return
    wanted = ["it", "th"] + [i["code"] for i in languages.added()]
    names = dict(cat.names or {})
    changed = False
    for code in wanted:
        current = getattr(cat, f"name_{code}", None) if code in ("it", "th") else names.get(code)
        if current:
            continue
        try:
            [text] = ai.translate_app_texts([cat.name_en], code)
        except (ai.AIError, ValueError):
            continue
        if not text:
            continue
        if code in ("it", "th"):
            setattr(cat, f"name_{code}", text[:80])
        else:
            names[code] = text[:80]
        changed = True
    if changed:
        cat.names = names
        cat.save()


@_staff_only
def categories_view(request):
    from django.db.models import Count
    cats = list(Category.objects.annotate(used=Count("transaction"))
                .select_related("parent").order_by("name_en"))
    generals = [c for c in cats if c.parent_id is None]
    by_parent = {}
    for c in cats:
        if c.parent_id:
            by_parent.setdefault(c.parent_id, []).append(c)
    for g in generals:
        g.specific = sorted(by_parent.get(g.pk, []), key=lambda c: c.name.lower())
        g.total = sum(c.used for c in g.specific) + g.used
    generals.sort(key=lambda c: c.name.lower())
    return render(request, "ledger/categories.html", {"generals": generals})


@_staff_only
def category_edit(request, pk=None):
    from django.db.models import Count
    from .forms import CategoryForm
    from django.db import transaction as dbt

    from .models import ImportLine, Rule
    cat = get_object_or_404(Category, pk=pk) if pk else None
    if cat is None:
        parent = Category.objects.filter(pk=request.GET.get("parent") or 0,
                                         parent__isnull=True).first()
        cat = Category(parent=parent, counts_as_spending=parent.counts_as_spending
                       if parent else True)
    used = Transaction.objects.filter(category=cat).count() if cat.pk else 0
    targets = Category.objects.specific().exclude(pk=cat.pk) if cat.pk else []

    if request.method == "POST" and request.POST.get("action") == "delete" and cat.pk:
        if cat.children.exists():
            messages.error(request, _("It has specific categories: move or delete them first."))
            return redirect("category_edit", pk=cat.pk)
        move_to = Category.objects.specific().filter(
            pk=request.POST.get("move_to") or 0).exclude(pk=cat.pk).first()
        if used and move_to is None:
            messages.error(request, _("Choose where its movements go."))
            return redirect("category_edit", pk=cat.pk)
        with dbt.atomic():
            if move_to:
                Transaction.objects.filter(category=cat).update(category=move_to)
                Rule.objects.filter(category=cat).update(category=move_to)
                ImportLine.objects.filter(category=cat).update(category=move_to)
            cat.delete()
        transfers.movements_changed()
        messages.success(request, _("Deleted."))
        return redirect("categories")

    form = CategoryForm(request.POST or None, instance=cat)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        _fill_category_names(saved)
        messages.success(request, _("Saved."))
        return redirect("categories")
    children = (cat.children.annotate(used=Count("transaction")).order_by("name_en")
                if cat.pk else [])
    return render(request, "ledger/category_form.html", {
        "form": form, "cat": cat, "used": used, "targets": targets, "children": children,
    }, status=400 if request.method == "POST" else 200)


# -- Profit and loss of the investments --------------------------------------

@login_required
def pnl_view(request):
    scope = "all" if request.GET.get("scope") == "all" else "mine"
    target = _display_currency(request)
    today = timezone.localdate()
    iyear = _int(request.GET.get("iyear"), None, 1900, today.year) if request.GET.get("iyear") else None
    summary = pnl.summarize(request.user, scope=scope, today=today, target=target,
                            instrument_year=iyear)
    biggest = max((abs(y.net) for y in summary.years), default=Decimal("0")) or Decimal("1")
    # The year's net result against the net worth it started with (1 January).
    valuer = networth.Valuer(request.user, scope=scope, target=target)
    bars = []
    for y in summary.years:
        start = valuer.at(date(y.year, 1, 1)).total
        bars.append({"y": y, "pct": int(abs(y.net) / biggest * 100), "nw_start": start,
                     "of_nw": y.net / start * 100 if start > 0 else None})
    return render(request, "ledger/pnl.html", {
        "s": summary, "total": summary.total, "bars": bars, "scope": scope, "target": target,
        "currencies": currencies.codes(),
        "realised": summary.realised[:100], "iyear": iyear,
        "iyears": [y.year for y in reversed(summary.years)],
        "losses": pnl.losses(request.user, scope=scope, today=timezone.localdate()),
        "show_scope": Account.objects.visible_to(request.user)
        .exclude(pk__in=reports.report_accounts(request.user, "mine")).exists(),
    })


# -- Users and which pages they see (admin only) -------------------------------

@_staff_only
def users_view(request):
    from django.contrib.auth import get_user_model

    from . import access
    from .models import SiteSettings
    users = list(get_user_model().objects.order_by("-is_staff", "username"))
    for u in users:
        Profile.objects.get_or_create(user=u)
    if request.method == "POST" and request.POST.get("form") == "menu":
        order = [k for k in request.POST.getlist("order") if k in access.NAV]
        phone = [k for k in order if request.POST.get(f"phone_{k}") == "1" and k != "add"]
        if len(phone) > access.MAX_MOBILE:
            messages.error(request, _("The phone bar has room for %(n)s entries.")
                           % {"n": access.MAX_MOBILE})
            return redirect(reverse("users") + "#menu")
        site = SiteSettings.get()
        site.nav_order, site.mobile_tabs = order, phone
        site.save()
        messages.success(request, _("Saved."))
        return redirect(reverse("users") + "#menu")
    if request.method == "POST":
        for u in users:
            if u.is_staff:
                continue
            u.profile.hidden_pages = [k for k in access.PAGES
                                      if request.POST.get(f"page_{u.pk}_{k}") != "1"]
            u.profile.save(update_fields=["hidden_pages"])
            active = request.POST.get(f"active_{u.pk}") == "1"
            if u.is_active != active:
                u.is_active = active
                u.save(update_fields=["is_active"])
        messages.success(request, _("Saved."))
        return redirect("users")
    rows = [{"u": u, "staff": u.is_staff,
             "pages": [(k, label, k not in set(u.profile.hidden_pages or []))
                       for k, (label, _names) in access.PAGES.items()]} for u in users]
    phone = access.mobile_tabs()
    menu = [{"key": k, "label": access.NAV[k][0], "icon": access.NAV[k][2],
             "phone": k in phone, "staff": access.NAV[k][4] == "staff", "add": k == "add"}
            for k in access.nav_order()]
    return render(request, "ledger/users.html", {"rows": rows, "pages": access.PAGES,
                                                 "menu": menu, "max_phone": access.MAX_MOBILE})



# -- Currencies (admin only) ------------------------------------------------------

@_staff_only
def currencies_view(request):
    import threading

    from .models import Currency, FxRate
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add":
            code = request.POST.get("code", "").strip().upper()
            if len(code) != 3 or not code.isalpha():
                messages.error(request, _("Use the 3-letter code, e.g. GBP."))
                return redirect("currencies")
            try:
                ecb = currencies.ecb_currencies()
            except Exception:
                ecb = {}
            name = request.POST.get("name", "").strip() or ecb.get(code, "")
            cur, created = Currency.objects.update_or_create(
                code=code, defaults={"name": name[:60], "ecb": code in ecb or code == "EUR",
                                     "active": True})
            if cur.ecb and code != "EUR":
                # Load the rate history in the background (a few seconds).
                threading.Thread(target=currencies.download, args=(code,), daemon=True).start()
                messages.success(request, _("%(c)s added: its exchange rates are being downloaded.")
                                 % {"c": code})
            else:
                messages.warning(request, _("%(c)s added. The daily download does not cover it: "
                                            "type its rates below.") % {"c": code})
        elif action == "toggle":
            cur = get_object_or_404(Currency, code=request.POST.get("code"))
            if cur.code != "EUR":
                cur.active = not cur.active
                cur.save(update_fields=["active"])
        elif action == "rate":
            cur = get_object_or_404(Currency, code=request.POST.get("code"))
            on = _parse_date(request.POST.get("date", ""))
            try:
                rate = Decimal(request.POST.get("rate", "").replace(",", "."))
            except Exception:
                rate = None
            if on and rate and rate > 0:
                currencies.add_manual_rate(cur.code, on, rate)
                messages.success(request, _("Saved."))
            else:
                messages.error(request, _("Enter a date and a rate above zero."))
        return redirect("currencies")
    rows = []
    for cur in Currency.objects.all():
        last = FxRate.objects.filter(base="EUR", quote=cur.code).order_by("-date").first()
        rows.append({"c": cur, "last": last,
                     "count": FxRate.objects.filter(base="EUR", quote=cur.code).count()})
    return render(request, "ledger/currencies.html", {"rows": rows,
                                                      "today": timezone.localdate()})


# -- Languages (admin only) ---------------------------------------------------------

@_staff_only
def languages_view(request):
    from . import languages
    if request.method == "POST":
        action = request.POST.get("action")
        code = request.POST.get("code", "")
        if action == "add" and code in languages.OFFERED:
            languages.add(code)
            messages.success(request, _(
                "%(l)s added. The Pi translates the app in the next minutes; then it can "
                "be chosen in Profile.") % {"l": languages.OFFERED[code]})
        elif action == "remove":
            languages.remove(code)
            messages.info(request, _("Removed."))
        return redirect("languages")
    built_in = [{"code": c, "name": n, "status": "ready", "built_in": True}
                for c, n in languages.BUILT_IN.items()]
    added = languages.added()
    taken = {i["code"] for i in added} | set(languages.BUILT_IN)
    return render(request, "ledger/languages.html", {
        "rows": built_in + added,
        "offered": sorted(((c, n) for c, n in languages.OFFERED.items() if c not in taken),
                          key=lambda cn: cn[1]),
        "translator": translate.enabled(),
    })


@_staff_only
def language_texts(request, code):
    from . import languages
    known = dict(settings.LANGUAGES)
    if code not in known and code not in languages.BUILT_IN:
        raise Http404
    if code == "en":
        raise Http404                     # English is the original
    here = f"{reverse('language_texts', args=[code])}?{request.GET.urlencode()}"
    store = f"lang_proposals_{code}"
    if request.method == "POST" and ("ai_one" in request.POST or "ai_page" in request.POST):
        # Ask the AI, keep its answers aside: they are shown before / after and
        # saved only with "Apply".
        from . import ai
        if not ai.enabled():
            messages.error(request, _("No AI configured (AI_PROVIDER / AI_API_KEY in .env)."))
            return redirect(here)
        if "ai_one" in request.POST:
            wanted = [request.POST.get("m_" + request.POST["ai_one"], "")]
        else:
            only_missing = request.POST.get("ai_page") == "missing"
            wanted = [request.POST.get("m_" + k[2:], "") for k, v in request.POST.items()
                      if k.startswith("t_") and (not only_missing or not v.strip())]
        current = dict(languages.catalogue(code))
        wanted = [m for m in wanted if m in current]
        try:
            found = languages.ai_proposals(wanted, code)
        except ai.RateLimited:
            messages.error(request, _("The AI's free limit is reached: try again in a minute "
                                      "(or tomorrow, at the daily limit)."))
            return redirect(here)
        except ai.AIError as e:
            messages.error(request, _("The AI did not answer: %(e)s") % {"e": str(e)[:120]})
            return redirect(here)
        proposals = {m: [current.get(m, ""), t] for m, t in found.items()
                     if t.strip() != current.get(m, "").strip()}
        request.session[store] = proposals
        if not proposals:
            messages.info(request, _("The AI suggests nothing different."))
        return redirect(here)
    if request.method == "POST" and "apply_ai" in request.POST:
        changes = {}
        for key in request.POST:
            if key.startswith("ok_"):
                n = key[3:]
                msgid, text = request.POST.get("pm_" + n, ""), request.POST.get("pa_" + n, "")
                if msgid and text.strip():
                    changes[msgid] = text.strip()
        if changes:
            languages.correct(code, changes)
        request.session.pop(store, None)
        messages.success(request, _("%(n)s texts saved.") % {"n": len(changes)})
        return redirect(here)
    if request.method == "POST" and "discard_ai" in request.POST:
        request.session.pop(store, None)
        return redirect(here)
    if request.method == "POST":
        changes = {}
        for key, value in request.POST.items():
            if key.startswith("t_"):
                original = request.POST.get("m_" + key[2:], "")
                if original:
                    changes[original] = value.strip()
        languages.correct(code, changes)
        messages.success(request, _("Saved."))
        return redirect(here)
    q = request.GET.get("q", "").strip().lower()
    rows = [(m, t) for m, t in languages.catalogue(code)
            if not q or q in m.lower() or q in t.lower()]
    page = Paginator(rows, 40).get_page(request.GET.get("page"))
    from . import ai
    return render(request, "ledger/language_texts.html", {
        "proposals": list(request.session.get(store, {}).items()),
        "ai_ready": ai.enabled(),
        "code": code, "name": known.get(code, code), "page": page, "q": q,
        "missing": sum(1 for _m, t in rows if not t)})


# -- Errors in the browser, written to the server's log (ledger/logs.py) -------

CLIENT_LOG_LIMIT = 20          # reports per user per hour: a loop must not fill the disk


@login_required
@require_POST
def client_error(request):
    """A JavaScript error on a page (static/js/app.js sends it): logged with
    who and which page, so it can be found in DATA_DIR/logs/app.log."""
    import json
    import logging

    from django.core.cache import cache
    from django.http import HttpResponse
    key = f"client-errors:{request.user.pk}"
    count = cache.get(key, 0)
    if count >= CLIENT_LOG_LIMIT:
        return HttpResponse(status=204)
    cache.set(key, count + 1, 3600)
    try:
        data = json.loads(request.body.decode("utf-8", errors="replace")[:8000] or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}

    def field(name, size=300):
        return " ".join(str(data.get(name) or "").split())[:size]
    # Errors of the app's own scripts are errors; the rest (browser extensions,
    # other sites' scripts, known browser noise, the voice button's network
    # problems) only warnings, so they do not raise the self-check alarm.
    ours = "/static/" in field("source", 200) or "/static/" in field("stack", 1500)
    noise = any(n in field("message") for n in ("ResizeObserver loop", "Script error."))
    level = logging.ERROR if ours and not noise else logging.WARNING
    logging.getLogger("ledger.client").log(
        level, "Browser error on %s: %s (%s:%s:%s) | %s | %s",
        field("page", 200), field("message"), field("source", 200), field("line", 10),
        field("column", 10), field("stack", 1500), request.META.get("HTTP_USER_AGENT", "")[:160])
    return HttpResponse(status=204)
