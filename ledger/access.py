"""Which pages each user may open (set by the admin on the Users page).

The admin (staff) always sees everything. For the other users every page
below is visible unless the admin switched it off (Profile.hidden_pages), so
a page added in the future is visible until the admin decides otherwise.

Always open: login/logout, Profile (password, language, widgets), the PWA
files and the widget summary (it has its own key). Admin only, never
grantable: Review, Fees, Categories, Users.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.utils.translation import gettext_lazy as _l

# key -> (label, URL names that belong to the page). Order = menu order.
PAGES = {
    "home": (_l("Overview"), ["home"]),
    "add": (_l("New transaction"), ["add", "add_parse", "add_suggest"]),
    "transactions": (_l("Transactions"), ["transactions", "transaction_edit",
                                          "transaction_detail"]),
    "net_worth": (_l("Net worth"), ["net_worth", "net_worth_goal"]),
    "operations": (_l("Operations"), ["trades", "trade_edit", "instrument_new", "instrument_edit"]),
    "assets": (_l("Assets"), ["assets", "asset_new", "asset_edit"]),
    "work_taxes": (_l("Work taxes"), ["work_taxes"]),
    "pnl": (_l("Profit and loss"), ["pnl"]),
    "fire": ("FIRE", ["fire"]),
    "reports": (_l("Reports"), ["reports"]),
    "budgets": (_l("Budgets"), ["budgets", "budget_new", "budget_edit"]),
    "checklist": (_l("Checklist"), ["checklist", "expected_new", "expected_edit"]),
    "tags": (_l("Tags"), ["tags", "tag_edit"]),
    "imports": (_l("Import"), ["imports", "import_detail"]),
    "accounts": (_l("Accounts"), ["accounts", "account_edit", "account_new"]),
}
URL_TO_PAGE = {name: key for key, (_label, names) in PAGES.items() for name in names}


# Menu entries: key -> (label, URL name, icon, other URL names that light it up,
# who sees it: a PAGES key, "staff" or None = everyone).
NAV = {
    "home": (_l("Overview"), "home", "home", [], "home"),
    "transactions": (_l("Transactions"), "transactions", "list",
                     ["transaction_edit", "transaction_detail"],
                     "transactions"),
    "net_worth": (_l("Net worth"), "net_worth", "coin", ["net_worth_goal"], "net_worth"),
    "trades": (_l("Operations"), "trades", "arrows", ["trade_edit", "instrument_new", "instrument_edit"],
               "operations"),
    "assets": (_l("Assets"), "assets", "wallet", ["asset_new", "asset_edit"], "assets"),
    "work_taxes": (_l("Work taxes"), "work_taxes", "file", [], "work_taxes"),
    "pnl": (_l("Profit and loss"), "pnl", "chart", [], "pnl"),
    "fire": ("FIRE", "fire", "flag", [], "fire"),
    "reports": (_l("Reports"), "reports", "chart", [], "reports"),
    "budgets": (_l("Budgets"), "budgets", "flag", ["budget_new", "budget_edit"], "budgets"),
    "checklist": (_l("Checklist"), "checklist", "check", ["expected_new", "expected_edit"],
                  "checklist"),
    "tags": (_l("Tags"), "tags", "globe", ["tag_edit"], "tags"),
    "imports": (_l("Import"), "imports", "upload", ["import_detail"], "imports"),
    "accounts": (_l("Accounts"), "accounts", "bank", ["account_edit", "account_new"], "accounts"),
    "add": (_l("New transaction"), "add", "plus", [], "add"),
    "review": (_l("Review"), "review", "check", [], "staff"),
    "fees": (_l("Fees"), "fees", "coin", ["fee_edit"], "staff"),
    "categories": (_l("Categories"), "categories", "list", ["category_new", "category_edit"],
                   "staff"),
    "currencies": (_l("Currencies"), "currencies", "coin", [], "staff"),
    "languages": (_l("Languages"), "languages", "globe", [], "staff"),
    "users": (_l("Users"), "users", "users", [], "staff"),
    "profile": (_l("Profile"), "profile", "settings", [], None),
}
# Menu groups, in this order, each with its colour. Inside a group the
# entries follow the admin's order (Users page).
GROUPS = [            # gettext_lazy written out: makemessages does not know "_l"
    ("everyday", gettext_lazy("Everyday"), "#1D9E75"),
    ("banks", gettext_lazy("Banks"), "#378ADD"),
    ("investing", gettext_lazy("Investing"), "#BA7517"),
    ("settings", gettext_lazy("Settings"), "#8a8f98"),
]
GROUP_OF = {
    "home": "everyday", "add": "everyday", "transactions": "everyday", "reports": "everyday",
    "budgets": "everyday", "checklist": "everyday", "tags": "everyday",
    "imports": "banks", "review": "banks", "accounts": "settings",
    "net_worth": "investing", "trades": "investing", "assets": "investing", "work_taxes": "investing", "pnl": "investing", "fire": "investing", "fees": "investing",
    "categories": "settings", "currencies": "settings", "languages": "settings",
    "users": "settings", "profile": "settings",
}
DEFAULT_MOBILE = ["home", "transactions", "reports", "profile"]
MAX_MOBILE = 4


def nav_order():
    from .models import SiteSettings
    saved = [k for k in SiteSettings.get().nav_order if k in NAV]
    return saved + [k for k in NAV if k not in saved]


def mobile_tabs():
    from .models import SiteSettings
    saved = [k for k in SiteSettings.get().mobile_tabs if k in NAV and k != "add"]
    return (saved or DEFAULT_MOBILE)[:MAX_MOBILE]


def _visible(user, key):
    who = NAV[key][4]
    if who is None:
        return True
    if who == "staff":
        return user.is_staff
    return can_see(user, who)


def nav_items(user, current=None):
    """The menu for this user: by group (GROUPS), in the admin's order inside
    each group. The first entry of a group carries its title."""
    order = nav_order()
    rank = {g: i for i, (g, _label, _color) in enumerate(GROUPS)}
    groups = {g: (label, color) for g, label, color in GROUPS}
    keys = sorted((k for k in order if _visible(user, k)),
                  key=lambda k: (rank.get(GROUP_OF.get(k, "settings"), 99), order.index(k)))
    items, last = [], None
    for key in keys:
        label, url, icon, others, _who = NAV[key]
        group = GROUP_OF.get(key, "settings")
        items.append({"key": key, "label": label, "url": url, "icon": icon,
                      "active": current == url or current in others,
                      "group": group, "color": groups[group][1],
                      "group_title": groups[group][0] if group != last else None})
        last = group
    return items


def hidden_pages(user):
    if not user.is_authenticated or user.is_staff:
        return set()
    profile = getattr(user, "profile", None)
    return set(profile.hidden_pages or []) if profile else set()


def allowed_pages(user):
    return [key for key in PAGES if key not in hidden_pages(user)]


def can_see(user, key):
    return key not in hidden_pages(user)


class PageAccessMiddleware:
    """Sends a user away from a page the admin has hidden for them."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        if match is None or not request.user.is_authenticated or request.user.is_staff:
            return None
        key = URL_TO_PAGE.get(match.url_name)
        hidden = hidden_pages(request.user)
        if key is None or key not in hidden:
            return None
        start = next((k for k in PAGES if k not in hidden), None)
        if key != "home":
            messages.info(request, _("This page is not available for your account."))
        if start is None:
            return redirect("profile")
        return redirect(PAGES[start][1][0])


def context(request):
    """`can` in every template: the set of pages the user may open."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"can": set()}
    match = getattr(request, "resolver_match", None)
    items = nav_items(user, match.url_name if match else None)
    by_key = {i["key"]: i for i in items}
    return {"can": set(allowed_pages(user)),
            "nav_items": [i for i in items if i["key"] != "add"],
            "mobile_items": [by_key[k] for k in mobile_tabs() if k in by_key],
            "can_add": "add" in by_key}
