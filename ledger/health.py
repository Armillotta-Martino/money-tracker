"""Self-check of the running app (manage.py check_health).

Run by cron every morning on the Pi and by scripts/deploy.sh right after an
update. Each check returns (status, code, values):

    ok        nothing to say
    warning   something to look at (e.g. prices a few days old)
    problem   something is broken (e.g. a page fails, no backup)

The result is saved in DATA_DIR/health.json; the admin sees the warnings and
problems on the Overview page (in their language: only codes and values are
stored, the text is made when the page is shown).
"""

import json
import shutil
import time
import traceback
from datetime import datetime, timedelta

from django.conf import settings
from django.db import connection
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.translation import gettext as _

OK, WARNING, PROBLEM = "ok", "warning", "problem"


def health_file():
    return settings.DATA_DIR / "health.json"


# -- The checks ----------------------------------------------------------------------

def check_database():
    with connection.cursor() as cur:
        cur.execute("PRAGMA quick_check")
        result = cur.fetchone()[0]
    return (OK, "database", {}) if result == "ok" else (PROBLEM, "database", {"detail": result})


def check_backup(now=None):
    now = now or time.time()
    files = sorted(settings.BACKUP_DIR.glob("db-*.sqlite3"), key=lambda p: p.stat().st_mtime)
    if not files:
        return PROBLEM, "backup_missing", {}
    hours = int((now - files[-1].stat().st_mtime) // 3600)
    return (OK if hours <= 36 else PROBLEM), "backup_age", {"hours": hours}


def check_offsite(now=None):
    """The copy on Google Drive (scripts/offsite_backup.sh on the Pi writes
    DATA_DIR/offsite.json after each try)."""
    try:
        info = json.loads((settings.DATA_DIR / "offsite.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return WARNING, "offsite_missing", {}
    if not info.get("ok"):
        return PROBLEM, "offsite_failed", {"detail": info.get("error") or "?"}
    at = datetime.fromisoformat(info["at"].replace("Z", "+00:00"))
    hours = int(((now or timezone.now()) - at).total_seconds() // 3600)
    return (OK if hours <= 36 else WARNING), "offsite_age", {"hours": hours}


def check_disk_health(now=None):
    """Signs of a failing SD card: errors in the kernel log, or the disk turned
    read-only (scripts/disk_check.sh on the Pi writes DATA_DIR/disk.json every
    morning). SD cards give no health numbers, so this is what can be seen."""
    try:
        info = json.loads((settings.DATA_DIR / "disk.json").read_text(encoding="utf-8"))
        at = datetime.fromisoformat(info["at"].replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError):
        return WARNING, "sdcard_missing", {}
    if info.get("readonly"):
        return PROBLEM, "sdcard_readonly", {}
    if info.get("errors"):
        return PROBLEM, "sdcard_errors", {"n": info["errors"], "last": info.get("last") or "?"}
    hours = int(((now or timezone.now()) - at).total_seconds() // 3600)
    if hours > 36:
        return WARNING, "sdcard_age", {"hours": hours}
    return OK, "sdcard", {"gb_day": info.get("written_gb_day")}


def check_exchange_rates(today):
    from .models import FxRate
    last = FxRate.objects.order_by("-date").values_list("date", flat=True).first()
    if last is None:
        return WARNING, "fx_missing", {}
    days = (today - last).days
    return (OK if days <= 5 else WARNING), "fx_age", {"days": days}


def check_prices(today):
    from . import prices
    from .models import Price
    instruments = list(prices.instruments_to_update())
    if not instruments:
        return OK, "prices_none", {}
    last = (Price.objects.filter(instrument__in=instruments).order_by("-date")
            .values_list("date", flat=True).first())
    if last is None:
        return WARNING, "prices_missing", {}
    days = (today - last).days
    return (OK if days <= 6 else WARNING), "prices_age", {"days": days}


def check_reference_rates(today):
    """Only when overnight rules use them (Fees page)."""
    from .models import OvernightRule, ReferenceRate
    if not OvernightRule.objects.exclude(reference=OvernightRule.NONE).exists():
        return OK, "reference_unused", {}
    late = []
    for currency, max_days in (("USD", 10), ("EUR", 75)):     # Euribor: monthly, published late
        last = (ReferenceRate.objects.filter(currency=currency).order_by("-date")
                .values_list("date", flat=True).first())
        if last is None or (today - last).days > max_days:
            late.append(currency)
    return (WARNING, "reference_age", {"currencies": ", ".join(late)}) if late \
        else (OK, "reference_age", {})


def check_translations():
    from . import translate
    from .models import Transaction
    if not translate.enabled():
        return OK, "translations_off", {}
    texts = set()
    for desc, bank, note in Transaction.objects.values_list("description", "bank_description",
                                                            "note"):
        for text in (desc or bank, note):
            if text and text.strip():
                texts.add(text.strip())
    texts = sorted(texts)
    waiting = set()
    for start in range(0, len(texts), 500):
        for items in translate.missing(texts[start:start + 500]).values():
            waiting.update(items)
    # A backlog is normal for a day after a big import (free AI tier).
    return (OK if len(waiting) <= 500 else WARNING), "translations_waiting", {"n": len(waiting)}


def check_disk():
    usage = shutil.disk_usage(settings.DATA_DIR)
    free_gb = round(usage.free / 1024 ** 3, 1)
    return (OK if free_gb >= 2 else WARNING), "disk_free", {"gb": free_gb}


def check_errors():
    """Errors written to the log (ledger/logs.py) in the last 24 hours."""
    from . import logs
    n, last = logs.recent_errors(hours=24)
    return (WARNING, "errors_logged", {"n": n, "last": last}) if n else (OK, "errors_logged", {})


def pages_for(user):
    """(URL, name) of every page this user can open, with a real object where a
    page needs one (first account, movement, category, …)."""
    from . import access
    from .models import Account, Category, ImportBatch, Transaction
    names = ["home", "add", "transactions", "net_worth", "assets", "trades", "pnl", "fire",
             "reports", "budgets", "budget_new", "checklist", "expected_new", "tags", "imports", "accounts", "profile"]
    if user.is_staff:
        names += ["review", "fees", "categories", "category_new", "currencies", "languages",
                  "users", "account_new", "asset_new"]
    urls = []
    for name in names:
        page = access.URL_TO_PAGE.get(name)
        if page and not access.can_see(user, page):
            continue
        urls.append((reverse(name), name))
    with_object = [
        ("account_edit", Account.objects.usable_by(user).first()),
        ("transaction_edit", Transaction.objects.visible_to(user)
         .filter(account__in=Account.objects.usable_by(user)).order_by("-date").first()),
        ("import_detail", ImportBatch.objects.filter(
            account__in=Account.objects.usable_by(user)).order_by("-id").first()),
    ]
    if user.is_staff:
        with_object += [("category_edit", Category.objects.order_by("id").first()),
                        ("fee_edit", Account.objects.visible_to(user).first())]
    for name, obj in with_object:
        if obj is None:
            continue
        page = access.URL_TO_PAGE.get(name)
        if page and not access.can_see(user, page):
            continue
        kwargs = {"account_pk": obj.pk} if name == "fee_edit" else {"pk": obj.pk}
        try:
            urls.append((reverse(name, kwargs=kwargs), name))
        except NoReverseMatch:
            pass
    return urls


def check_pages():
    """Open every page as every active user: a page that crashes is a problem."""
    from django.contrib.auth import get_user_model
    from django.test import Client
    broken = []
    host = (settings.ALLOWED_HOSTS or ["localhost"])[-1]
    for user in get_user_model().objects.filter(is_active=True):
        client = Client(HTTP_HOST=host)
        client.force_login(user)
        for url, name in pages_for(user):
            try:
                resp = client.get(url, secure=True)
                if resp.status_code >= 500:
                    broken.append(f"{user.username} {url} ({resp.status_code})")
            except Exception as e:  # noqa: BLE001 - the report must go on
                broken.append(f"{user.username} {url} ({type(e).__name__}: {e})")
                traceback.print_exc()
        client.logout()
    return (PROBLEM, "pages_broken", {"pages": "; ".join(broken)}) if broken \
        else (OK, "pages", {})


def run(pages=True):
    today = timezone.localdate()
    checks = [check_database, check_backup, check_offsite, lambda: check_exchange_rates(today),
              lambda: check_prices(today), lambda: check_reference_rates(today),
              check_translations, check_disk, check_disk_health, check_errors]
    if pages:
        checks.append(check_pages)
    results = []
    for check in checks:
        try:
            status, code, values = check()
        except Exception as e:  # noqa: BLE001 - one failing check must not hide the others
            status, code, values = PROBLEM, "check_failed", {"detail": f"{type(e).__name__}: {e}"}
        results.append({"status": status, "code": code, "values": values})
    report = {"checked_at": timezone.now().isoformat(), "results": results}
    health_file().write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


# -- Shown to the admin ------------------------------------------------------------------

def describe(code, values):
    """The text of a result, in the active language."""
    texts = {
        "database": _("The database has errors: %(detail)s"),
        "backup_missing": _("No backup found."),
        "backup_age": _("The last backup is %(hours)s hours old."),
        "offsite_missing": _("The backups are not copied to Google Drive yet (README, Off-site backup)."),
        "offsite_failed": _("The copy of the backup to Google Drive failed: %(detail)s"),
        "offsite_age": _("The last copy on Google Drive is %(hours)s hours old."),
        "fx_missing": _("No exchange rates downloaded yet."),
        "fx_age": _("The exchange rates are %(days)s days old."),
        "prices_missing": _("No investment prices downloaded yet."),
        "prices_age": _("The investment prices are %(days)s days old."),
        "reference_age": _("Old or missing reference rates for overnight costs: %(currencies)s."),
        "translations_waiting": _("%(n)s texts are waiting to be translated."),
        "disk_free": _("Only %(gb)s GB free on the disk."),
        "sdcard_missing": _("The SD card is not checked yet (README, SD card check)."),
        "sdcard_readonly": _("The disk of the Pi turned read-only: the SD card is probably failing. Replace it and restore the last backup."),
        "sdcard_errors": _("%(n)s disk errors in the last 24 hours: the SD card may be failing. Last: %(last)s"),
        "sdcard_age": _("The SD card check has not run for %(hours)s hours."),
        "errors_logged": _("%(n)s errors in the log in the last 24 hours (data/logs/app.log). Last: %(last)s"),
        "pages_broken": _("Some pages fail to open: %(pages)s"),
        "check_failed": _("A check could not run: %(detail)s"),
        "stale": _("The self-check has not run since %(when)s."),
    }
    text = texts.get(code, code)
    try:
        return text % values if values else text
    except (KeyError, TypeError, ValueError):
        return text


def summary(now=None):
    """[text] of the warnings and problems of the last self-check, for the
    Overview page of the admin (empty when all is fine)."""
    try:
        report = json.loads(health_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    lines = [describe(r["code"], r.get("values") or {})
             for r in report.get("results", []) if r.get("status") in (WARNING, PROBLEM)]
    try:
        checked = datetime.fromisoformat(report["checked_at"])
        if (now or timezone.now()) - checked > timedelta(days=2):
            lines.append(describe("stale", {"when": timezone.localtime(checked)
                                            .strftime("%Y-%m-%d %H:%M")}))
    except (KeyError, ValueError):
        pass
    return lines
