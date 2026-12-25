"""Read-only summary for home-screen widgets, opened with a WidgetKey.

Send the key in the header "Authorization: Bearer <key>" (Scriptable on
iPhone). Apps that cannot send headers (KWGT on Android) may use ?key=<key>;
the key then appears in the Cloudflare logs, which is why it can only read
these few totals and can be revoked at any time in Profile.
"""

import hashlib
import secrets

from django.utils import timezone

from . import networth, reports
from .models import Profile, WidgetKey


def new_key(user, name):
    """Create a key. Returns (WidgetKey, the key text to show once)."""
    raw = "mk_" + secrets.token_urlsafe(32)
    obj = WidgetKey.objects.create(user=user, name=name[:60] or "Widget",
                                   key_hash=hashlib.sha256(raw.encode()).hexdigest())
    return obj, raw


def user_for(raw):
    if not raw or not raw.startswith("mk_"):
        return None
    digest = hashlib.sha256(raw.encode()).hexdigest()
    obj = WidgetKey.objects.filter(key_hash=digest).select_related("user").first()
    if obj is None or not obj.user.is_active:
        return None
    WidgetKey.objects.filter(pk=obj.pk).update(last_used=timezone.now())
    return obj.user


def summary(user):
    profile = Profile.objects.get(user=user)
    today = timezone.localdate()
    target = profile.display_currency
    worth = networth.Valuer(user, scope="all", target=target).at(today)
    month = reports.summarize(user, today.replace(day=1), today, target)
    from .access import can_see
    return {
        "currency": target,
        "date": today.isoformat(),
        # Not shown when the admin has hidden the Net worth page for this user.
        "net_worth": str(worth.total) if can_see(user, "net_worth") else None,
        "month_spending": str(month.spending.quantize(networth.CENT)),
        "month_income": str(month.income.quantize(networth.CENT)),
        "top_categories": [{"name": c.name, "icon": c.display_icon,
                            "amount": str(v.quantize(networth.CENT))}
                           for c, v in month.by_category[:3]],
        "uncategorised": month.uncategorised,
    }



def ready_script(site, key):
    """The iPhone widget script (static/widget/money-widget.js) with this
    site's address and the new key filled in, ready to paste in Scriptable."""
    import json

    from django.contrib.staticfiles import finders
    path = finders.find("widget/money-widget.js")
    if not path:
        return ""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    text = text.replace('const SITE = "https://money.example.com";',
                        f"const SITE = {json.dumps(site)};", 1)
    return text.replace('const KEY = "mk_...";', f"const KEY = {json.dumps(key)};", 1)
