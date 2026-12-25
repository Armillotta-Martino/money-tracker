"""Error log of the app.

Server errors (a page that crashes, with the full traceback), security
warnings (CSRF, wrong host), the app's own warnings and the errors that
happen in the browser (sent by static/js/app.js) are written to
DATA_DIR/logs/app.log, kept on the Pi's disk across rebuilds, and to the
container's output (docker compose logs). Each line says who and which page:

    2026-12-01 09:14:03 ERROR django.request [alex GET /reports/] Internal Server Error: ...

Read it on the Pi:  tail -n 200 ~/money/data/logs/app.log

Every page opened and every form sent also gets one line in
DATA_DIR/logs/requests.log (logger "ledger.requests"), so what led to a
wrong number can be followed even when nothing crashed:

    2026-12-03 10:31:07 INFO ledger.requests [alex GET /reports/] 200 412ms ?year=2026&month=9&...
    2026-12-03 10:32:15 INFO ledger.requests [alex POST /checklist/] 302 88ms action=tick_account

Only the address and, for a form, its button (`action`) are written: never
amounts, descriptions or passwords. Static files, the service worker and
the server's health checks are left out. A page slower than SLOW_MS is
also a WARNING in app.log.

Read it on the Pi:  tail -n 100 ~/money/data/logs/requests.log
"""

import contextvars
import logging
import re
import time
from datetime import datetime, timedelta, timezone as dt_timezone

from django.conf import settings

_where = contextvars.ContextVar("log_where", default="-")
requests_log = logging.getLogger("ledger.requests")
slow_log = logging.getLogger("ledger.slow")
SLOW_MS = 2000
# Not worth a line: files, the service worker, the health checks.
_QUIET = ("/static/", "/media/", "/sw.js", "/manifest", "/favicon", "/log/client-error/")


class RequestContextMiddleware:
    """Remembers who is asking for which page, for every log line written
    while the request runs."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        name = user.get_username() if user is not None and user.is_authenticated else "anonymous"
        token = _where.set(f"{name} {request.method} {request.path}")
        start = time.monotonic()
        status = 500
        try:
            response = self.get_response(request)
            status = response.status_code
            return response
        finally:
            ms = int((time.monotonic() - start) * 1000)
            try:
                _log_request(request, status, ms)
            except Exception:           # the log must never break a page
                pass
            _where.reset(token)


def _log_request(request, status, ms):
    if request.path.startswith(_QUIET):
        return
    if (request.path == "/login/" and request.method == "GET"
            and request.META.get("REMOTE_ADDR") == "127.0.0.1"
            and request.headers.get("User-Agent", "").startswith("Python-urllib")):
        return                          # the container's health check, every minute
    extra = []
    if request.GET:
        extra.append("?" + request.GET.urlencode()[:300])
    if request.method == "POST":
        action = request.POST.get("action") or next(
            (k for k in ("delete", "save", "confirm", "link_sure") if k in request.POST), "")
        if action:
            extra.append(f"action={action[:40]}")
    if request.headers.get("X-Requested-With") == "fetch":
        extra.append("(script)")
    requests_log.info("%s %sms %s", status, ms, " ".join(extra))
    if ms >= SLOW_MS:
        slow_log.warning("Slow page: %sms %s", ms, " ".join(extra))


class ContextFilter(logging.Filter):
    def filter(self, record):
        request = getattr(record, "request", None)
        if request is not None and _where.get() == "-":
            user = getattr(request, "user", None)
            name = user.get_username() if user is not None and user.is_authenticated else "anonymous"
            record.where = f"{name} {getattr(request, 'method', '')} {getattr(request, 'path', '')}"
        else:
            record.where = _where.get()
        return True


class UTCFormatter(logging.Formatter):
    """Timestamps in UTC, like the container's clock, whatever TIME_ZONE is."""
    converter = time.gmtime


def log_file():
    return settings.DATA_DIR / "logs" / "app.log"


LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (ERROR|CRITICAL) (\S+) \[[^\]]*\] (.*)$")


def recent_errors(hours=24, now=None, tail_bytes=512 * 1024):
    """(count, last message) of the errors logged in the last `hours` (UTC
    timestamps), read from the end of the log file."""
    path = log_file()
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - tail_bytes))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return 0, ""
    since = (now or datetime.now(dt_timezone.utc)).replace(tzinfo=None) - timedelta(hours=hours)
    count, last = 0, ""
    for line in text.splitlines():
        m = LINE_RE.match(line)
        if not m:
            continue
        try:
            when = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if when >= since:
            count += 1
            last = m.group(4)[:160]
    return count, last
