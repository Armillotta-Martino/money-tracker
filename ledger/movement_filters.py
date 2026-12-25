"""The filters of the movement lists (Transactions and Review), in one place.

All of them come from the query string, so a filtered list can be bookmarked
or linked (the Overview links to ?category=12, Reports to ?month=…&type=…).

- q             words in the description, the bank text or the note
- account       one or more accounts (repeat the parameter)
- category      one or more categories; a general one counts its specific
                ones; "none" = uncategorised
- not_category  categories to leave out (same rules); "none" leaves out the
                uncategorised ones
- tag           one or more tags (a movement with any of them); "none" =
                movements without tags
- not_tag       tags to leave out
- min / max     amount without sign, in the account's currency (500 finds
                −500 and +500)
- currency      the account's currency (amounts compare well within one)
- type          out / in / transfer (views._filter_type)
- who           u<id> = that person's (spent by them, or on their account
                with nobody else set); shared = the shared ones
- origin        imported (from a statement) / hand (typed in the app) /
                sheets (the Google Sheets history)
- note          yes = only movements with a note
- date_from / date_to, month (Transactions), status (Review)
"""

from decimal import Decimal, InvalidOperation

from django.db.models import Q
from django.db.models.functions import Abs

MULTI = ("account", "category", "not_category", "tag", "not_tag")
SINGLE = ("q", "min", "max", "currency", "type", "who", "origin", "note")


def _amount(raw):
    raw = (raw or "").strip().replace(" ", "").replace(",", "")
    if not raw:
        return None
    try:
        value = abs(Decimal(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _ids(values, allow_none=False):
    out = []
    for v in values:
        v = (v or "").strip()
        if v.isdigit():
            out.append(int(v))
        elif allow_none and v == "none" and "none" not in out:
            out.append("none")
    return out


def _category_q(ids):
    """Movements of these categories (a general one with its specific ones)."""
    q = Q(pk__in=[])
    numbers = [i for i in ids if i != "none"]
    if numbers:
        q |= Q(category_id__in=numbers) | Q(category__parent_id__in=numbers)
    if "none" in ids:
        q |= Q(category__isnull=True)
    return q


def _tag_q(ids):
    q = Q(pk__in=[])
    numbers = [i for i in ids if i != "none"]
    if numbers:
        q |= Q(tags__in=numbers)
    if "none" in ids:
        q |= Q(tags__isnull=True)
    return q


def read(request):
    """The filters of the request, cleaned: lists for the multiple ones."""
    return parse(request.GET)


def parse(get):
    """Like read, from a QueryDict."""
    f = {k: get.get(k, "").strip() for k in SINGLE}
    f["account"] = _ids(get.getlist("account"))
    f["category"] = _ids(get.getlist("category"), allow_none=True)
    f["not_category"] = _ids(get.getlist("not_category"), allow_none=True)
    f["tag"] = _ids(get.getlist("tag"), allow_none=True)
    f["not_tag"] = _ids(get.getlist("not_tag"), allow_none=True)
    for key in ("min", "max"):
        value = _amount(f[key])
        f[key] = "" if value is None else format(value.normalize(), "f")
    f["currency"] = f["currency"].upper()[:8] if f["currency"].isalpha() else ""
    if f["type"] not in ("out", "in", "transfer"):
        f["type"] = ""
    if f["origin"] not in ("imported", "hand", "sheets"):
        f["origin"] = ""
    if f["note"] != "yes":
        f["note"] = ""
    return f


def apply(qs, f):
    """Filter the movements `qs` with `f` (from read)."""
    from .views import _filter_type
    if f["q"]:
        from .translate import search_ids
        own = (Q(description__icontains=f["q"]) | Q(bank_description__icontains=f["q"])
               | Q(payee__icontains=f["q"])
               | Q(note__icontains=f["q"]))
        qs = qs.filter(own | Q(pk__in=search_ids(qs.exclude(own), f["q"])))
    if f["account"]:
        qs = qs.filter(account_id__in=f["account"])
    if f["category"]:
        qs = qs.filter(_category_q(f["category"]))
    if f["not_category"]:
        qs = qs.exclude(_category_q(f["not_category"]))
    if f["tag"]:
        # Through a subquery: a movement with two of the tags stays one row.
        from .models import Transaction
        qs = qs.filter(pk__in=Transaction.objects.filter(_tag_q(f["tag"])).values("pk"))
    if f["not_tag"]:
        from .models import Transaction
        qs = qs.exclude(pk__in=Transaction.objects.filter(_tag_q(f["not_tag"])).values("pk"))
    if f["min"] or f["max"]:
        qs = qs.annotate(size=Abs("amount"))
        if f["min"]:
            qs = qs.filter(size__gte=Decimal(f["min"]))
        if f["max"]:
            qs = qs.filter(size__lte=Decimal(f["max"]))
    if f["currency"]:
        qs = qs.filter(account__currency=f["currency"])
    qs = _filter_type(qs, f["type"])
    if f["who"] == "shared":
        qs = qs.filter(shared_expense=True)
    elif f["who"][1:].isdigit():
        uid = int(f["who"][1:])
        qs = qs.filter(shared_expense=False).filter(
            Q(spent_by_id=uid) | Q(spent_by__isnull=True, account__owner_id=uid))
    if f["origin"] == "imported":
        qs = qs.filter(import_batch__isnull=False)
    elif f["origin"] == "sheets":
        qs = qs.filter(source__startswith="sheets")
    elif f["origin"] == "hand":
        qs = qs.filter(import_batch__isnull=True, source="")
    if f["note"]:
        qs = qs.exclude(note="")
    return qs


def advanced(f):
    """True when a filter of the folded panel is set (it opens by itself)."""
    return any(f[k] for k in (*MULTI, "min", "max", "currency", "type", "who", "origin",
                              "note", "date_from", "date_to", "status") if k in f)


def options(user):
    """What the filter panel offers."""
    from django.contrib.auth import get_user_model

    from .forms import person_name
    from .models import Account, Category
    from .tags import visible as tags_visible
    accounts = list(Account.objects.visible_to(user).order_by("name"))
    cats = list(Category.objects.select_related("parent").order_by("name_en"))
    groups = [(g, [c for c in cats if c.parent_id == g.pk]) for g in cats if g.parent_id is None]
    groups.sort(key=lambda gc: gc[0].name.lower())
    return {
        "accounts": accounts,
        "category_groups": groups,
        "tags": list(tags_visible(user).order_by("name")),
        "currencies": sorted({a.currency for a in accounts}),
        "people": [(f"u{u.pk}", person_name(u))
                   for u in get_user_model().objects.filter(is_active=True).order_by("username")],
    }


# -- Recent and saved filters (SavedFilter) ----------------------------------

RECENT = 5                       # last filters kept for each list
# Everything that filters; not the page, sorting or paging.
KEYS = (*MULTI, *SINGLE, "date_from", "date_to", "month", "status")


def query_of(get):
    """The filters of a query string, in a fixed order ("" when none):
    the same filters always give the same text."""
    from urllib.parse import urlencode
    pairs = sorted((k, v.strip()) for k in KEYS for v in get.getlist(k) if v.strip())
    return urlencode(pairs)


def remember(user, page, get):
    """A filtered list was opened: its filters become the most recent ones
    (kept RECENT, without a name). Saved ones with the same filters are only
    marked as used."""
    from django.utils import timezone

    from .models import SavedFilter
    query = query_of(get)
    if not query:
        return
    mine = SavedFilter.objects.filter(user=user, page=page)
    if mine.filter(query=query, name="").update(used_at=timezone.now()) == 0:
        SavedFilter.objects.create(user=user, page=page, query=query)
    old = list(mine.filter(name="").order_by("-used_at").values_list("pk", flat=True)[RECENT:])
    if old:
        SavedFilter.objects.filter(pk__in=old).delete()


def describe(query, fo):
    """A short label for stored filters: "Grab · Food · ≥ 500 · 2026-11"."""
    from django.http import QueryDict
    from django.utils.translation import gettext as _
    get = QueryDict(query)
    f = parse(get)
    accounts = {a.pk: a.name for a in fo["accounts"]}
    cats = {}
    for g, children in fo["category_groups"]:
        cats[g.pk] = g.name
        cats.update({c.pk: c.name for c in children})
    cats["none"] = _("Uncategorised")
    tags = {t.pk: f"#{t.name}" for t in fo["tags"]}
    tags["none"] = _("No tag")
    people = dict(fo["people"])
    parts = []
    if f["q"]:
        parts.append(f"“{f['q']}”")
    parts += [accounts[a] for a in f["account"] if a in accounts]
    parts += [cats[c] for c in f["category"] if c in cats]
    parts += [f"− {cats[c]}" for c in f["not_category"] if c in cats]
    parts += [tags[t] for t in f["tag"] if t in tags]
    parts += [f"− {tags[t]}" for t in f["not_tag"] if t in tags]
    if f["min"] and f["max"]:
        parts.append(f"{f['min']}–{f['max']}")
    elif f["min"]:
        parts.append(f"≥ {f['min']}")
    elif f["max"]:
        parts.append(f"≤ {f['max']}")
    if f["currency"]:
        parts.append(f["currency"])
    types = {"out": _("Expense"), "in": _("Income"), "transfer": _("Transfers")}
    if f["type"]:
        parts.append(types[f["type"]])
    if f["who"] == "shared":
        parts.append(_("Shared"))
    elif f["who"] in people:
        parts.append(people[f["who"]])
    origins = {"imported": _("Statement import"), "hand": _("Typed in the app"),
               "sheets": _("Google Sheets history")}
    if f["origin"]:
        parts.append(origins[f["origin"]])
    if f["note"]:
        parts.append(_("Only with a note"))
    month = get.get("month", "")
    if month:
        parts.append(month)
    date_from, date_to = get.get("date_from", ""), get.get("date_to", "")
    if date_from or date_to:
        parts.append(f"{date_from or '…'} → {date_to or '…'}")
    status = {"todo": _("To check"), "done": _("Confirmed")}.get(get.get("status", ""))
    if status:
        parts.append(status)
    label = " · ".join(parts) or query
    return label if len(label) <= 70 else label[:69] + "…"


def shortcuts(user, page, get, fo):
    """(recent, saved) for the list: [(label, query, saved filter)], the
    filters on now left out of the recent ones (and of the saved ones, the
    list marks them)."""
    from .models import SavedFilter
    now = query_of(get)
    rows = list(SavedFilter.objects.filter(user=user, page=page))
    recent = [(describe(r.query, fo), r.query, r) for r in rows if not r.name and r.query != now]
    saved = sorted(((r.name, r.query, r) for r in rows if r.name), key=lambda x: x[0].lower())
    return recent, saved
