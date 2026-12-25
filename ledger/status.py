"""App status for the admin's Profile: AI use against the free daily limits,
translations still to do, the last self-check, errors, backups and storage.

Everything here is cheap to read on every visit: the slow counts (movement
texts waiting for a translation) come from the morning self-check."""

import json
import shutil
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.db.models import Sum


def ai_usage(days=7):
    """AI use for the App status card: the meters count the last 24 hours (the
    window of Groq's limits, ai.last_24h), the table one row per UTC day."""
    from . import ai
    from .models import AIUsage
    today = datetime.now(dt_timezone.utc).date()
    rows = list(AIUsage.objects.filter(day__gt=today - timedelta(days=days)).order_by("-day"))
    by_day = {}
    for r in rows:
        d = by_day.setdefault(r.day, {"day": r.day, "requests": 0, "tokens": 0, "limited": 0})
        d["requests"] += r.requests
        d["tokens"] += r.tokens
        d["limited"] += r.limited
    last_limit = max((r for r in rows if r.last_limit_at), key=lambda r: r.last_limit_at,
                     default=None)
    is_groq = ai.provider() == "groq" or (not ai.enabled() and any(r.provider == "groq" for r in rows))
    # Groq's limits count the last 24 hours, not the calendar day: so do the meters.
    used, requests = ai.last_24h(name=ai.provider() or ("groq" if is_groq else ""))
    said = max((r for r in rows if r.groq_used_at), key=lambda r: r.groq_used_at, default=None)
    token_limit = settings.AI_DAILY_TOKENS if is_groq else None
    request_limit = settings.AI_DAILY_REQUESTS if is_groq else None
    return {
        "enabled": ai.enabled(), "provider": ai.provider(), "model": ai.model(),
        "has_data": bool(rows),
        "today": {"tokens": used, "requests": requests,
                  "token_limit": token_limit, "request_limit": request_limit,
                  "token_pct": min(100, round(used * 100 / token_limit)) if token_limit else None,
                  "request_pct": (min(100, round(requests * 100 / request_limit))
                                  if request_limit else None),
                  "groq_said": ({"tokens": said.groq_used, "at": said.groq_used_at}
                                if said and datetime.now(dt_timezone.utc) - said.groq_used_at
                                < timedelta(hours=24) else None),
                  "reserved": settings.AI_RESERVED_TOKENS if is_groq else None},
        "days": [by_day.get(today - timedelta(days=i), {"day": today - timedelta(days=i),
                                                        "requests": 0, "tokens": 0, "limited": 0})
                 for i in range(days)],
        "last_limit": last_limit,
        "total_tokens": AIUsage.objects.aggregate(i=Sum("input_tokens"), o=Sum("output_tokens")),
    }


def ui_languages():
    """[(code, name, missing, total)] of the app's own texts, per language."""
    from . import languages
    items = [("it", "Italiano"), ("th", "ไทย")] + [(i["code"], i.get("name", i["code"]))
                                                   for i in languages.added()]
    result = []
    for code, name in items:
        try:
            texts = languages.catalogue(code)
        except Exception:  # noqa: BLE001 - a broken catalogue must not break the page
            continue
        missing = sum(1 for _msgid, text in texts if not text)
        result.append({"code": code, "name": name, "missing": missing, "total": len(texts)})
    return result


def self_check():
    """The last self-check (health.json): when, and its results."""
    from . import health
    try:
        report = json.loads(health.health_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    results = report.get("results", [])
    values = {r["code"]: r.get("values") or {} for r in results}
    return {
        "checked_at": datetime.fromisoformat(report["checked_at"]) if report.get("checked_at") else None,
        "problems": [health.describe(r["code"], r.get("values") or {}) for r in results
                     if r.get("status") in (health.WARNING, health.PROBLEM)],
        "translations_waiting": values.get("translations_waiting", {}).get("n"),
        "translations_off": "translations_off" in values,
        "backup_hours": values.get("backup_age", {}).get("hours"),
    }


def storage():
    from .models import BankDocument
    db = Path(settings.DATABASES["default"]["NAME"])
    docs = BankDocument.objects.aggregate(size=Sum("size"))
    backups = sorted(Path(settings.BACKUP_DIR).glob("db-*.sqlite3"),
                     key=lambda p: p.stat().st_mtime) if Path(settings.BACKUP_DIR).exists() else []
    return {
        "db_bytes": db.stat().st_size if db.exists() else 0,
        "documents": BankDocument.objects.count(), "documents_bytes": docs["size"] or 0,
        "free_gb": round(shutil.disk_usage(settings.DATA_DIR).free / 1024 ** 3, 1),
        "last_backup": (datetime.fromtimestamp(backups[-1].stat().st_mtime, dt_timezone.utc)
                        if backups else None),
        "backups": len(backups),
    }


def errors():
    from . import logs
    n, last = logs.recent_errors(hours=24)
    return {"n": n, "last": last}


def everything():
    return {"ai": ai_usage(), "languages": ui_languages(), "check": self_check(),
            "storage": storage(), "errors": errors()}
