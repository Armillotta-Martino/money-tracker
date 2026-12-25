"""The error log: who and which page on every line, browser errors sent by
app.js, and the self-check counting the errors of the last day."""

import json
import logging
import tempfile
from datetime import datetime, timezone as dt_timezone
from pathlib import Path
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from . import health, logs
from .tests_pages import Base


class _Keep(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []
        self.addFilter(logs.ContextFilter())

    def emit(self, record):
        self.records.append(record)


class ClientErrorTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.keep = _Keep()
        logging.getLogger("ledger.client").addHandler(self.keep)

    def tearDown(self):
        logging.getLogger("ledger.client").removeHandler(self.keep)
        super().tearDown()

    def post(self, **data):
        return self.client.post(reverse("client_error"), json.dumps(data),
                                content_type="application/json")

    def test_browser_error_is_logged_with_who_and_where(self):
        self.login()
        resp = self.post(page="/add/", message="TypeError: x is undefined", source="https://money.example/static/js/app.js",
                         line=12, column=3, stack="at fill (app.js:12:3)")
        self.assertEqual(resp.status_code, 204)
        rec = self.keep.records[-1]
        self.assertEqual(rec.levelname, "ERROR")
        self.assertIn("Browser error on /add/: TypeError: x is undefined (https://money.example/static/js/app.js:12:3)", rec.getMessage())
        self.assertEqual(rec.where, "alex POST /log/client-error/")

    def test_only_logged_in_and_limited(self):
        self.assertEqual(self.post(message="x").status_code, 302)       # to the login page
        self.assertEqual(self.keep.records, [])
        self.login()
        for _ in range(30):
            self.post(message="loop")
        self.assertEqual(len(self.keep.records), 20)

    def test_bad_body_is_still_fine(self):
        self.login()
        resp = self.client.post(reverse("client_error"), "not json", content_type="text/plain")
        self.assertEqual(resp.status_code, 204)

    def test_pages_carry_the_report_address(self):
        self.login()
        self.assertContains(self.client.get(reverse("home")), 'name="client-log"')


class RecentErrorTests(Base):
    def test_counts_only_the_last_day(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "logs").mkdir()
        (tmp / "logs" / "app.log").write_text(
            "2026-11-29 08:00:00 ERROR django.request [alex GET /a/] Old one\n"
            "2026-11-30 20:00:00 WARNING ledger.voice [- ] Not an error\n"
            "2026-11-30 21:00:00 ERROR django.request [alex GET /reports/] Internal Server Error: /reports/\n"
            "Traceback (most recent call last):\n"
            "2026-12-01 07:00:00 ERROR ledger.client [alex POST /log/] Browser error on /add/: boom\n",
            encoding="utf-8")
        now = datetime(2026, 12, 1, 9, 0, tzinfo=dt_timezone.utc)
        with override_settings(DATA_DIR=tmp):
            self.assertEqual(logs.recent_errors(now=now), (2, "Browser error on /add/: boom"))
            status, code, values = health.check_errors()
        self.assertEqual(code, "errors_logged")      # its count depends on today's date
        with override_settings(DATA_DIR=tmp), \
                mock.patch("ledger.logs.recent_errors", return_value=(2, "boom")):
            self.assertEqual(health.check_errors(),
                             (health.WARNING, "errors_logged", {"n": 2, "last": "boom"}))
        from django.utils import translation
        with translation.override("en"):                 # whatever an earlier test left active
            self.assertIn("2 errors in the log",
                          health.describe("errors_logged", {"n": 2, "last": "x"}))

    def test_no_file_no_errors(self):
        with override_settings(DATA_DIR=Path(tempfile.mkdtemp())):
            self.assertEqual(logs.recent_errors(), (0, ""))
            self.assertEqual(health.check_errors()[0], health.OK)


class BackgroundTranslationTests(Base):
    """Translations started after a save run in a thread: run it here instead."""

    def run_later(self, *texts):
        from unittest import mock as m

        from . import translate

        class Now:                               # a "thread" that runs at once
            def __init__(self, target, daemon=None):
                self.target = target

            def start(self):
                self.target()
        with m.patch.dict("os.environ", {"AI_PROVIDER": "groq", "AI_API_KEY": "test-key"}), \
                m.patch.object(translate.threading, "Thread", Now), \
                self.captureOnCommitCallbacks(execute=True):
            translate.ensure_later(*texts)

    def test_one_batch_and_stop_at_the_rate_limit(self):
        from unittest import mock as m

        from . import ai
        calls = []

        def limited(chunk, target):
            calls.append(len(chunk))
            raise ai.RateLimited("Groq rate limit", daily=False)
        with m.patch("ledger.ai.translate_many", side_effect=limited), \
                self.assertLogs("ledger.translate", "WARNING") as logs:
            self.run_later("uno", "due", "tre")
        self.assertEqual(calls, [3])                                      # one request, then stop
        self.assertIn("stopped by the AI limit (of the minute)", logs.output[0])
        self.assertNotIn("ERROR", " ".join(logs.output))

    def test_database_gone_is_a_warning(self):
        from unittest import mock as m

        from django.db import OperationalError
        with m.patch("ledger.translate.ensure_many",
                     side_effect=OperationalError("unable to open database file")), \
                self.assertLogs("ledger.translate", "WARNING") as logs:
            self.run_later("uno")
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].levelname, "WARNING")
        self.assertIn("database not available", logs.output[0])

    def test_other_failures_are_still_errors(self):
        from unittest import mock as m
        with m.patch("ledger.translate.ensure_many", side_effect=ValueError("bug")), \
                self.assertLogs("ledger.translate", "ERROR"):
            self.run_later("uno")


class RequestLogTests(Base):
    """One line per page opened or form sent, without what was typed."""

    def setUp(self):
        super().setUp()
        self.keep = _Keep()
        logging.getLogger("ledger.requests").addHandler(self.keep)

    def tearDown(self):
        logging.getLogger("ledger.requests").removeHandler(self.keep)
        super().tearDown()

    def lines(self):
        return [(r.where, r.getMessage()) for r in self.keep.records]

    def test_pages_and_buttons(self):
        self.client.force_login(self.me)
        self.client.get("/reports/?year=2026&month=9")
        where, msg = self.lines()[-1]
        self.assertTrue(where.endswith("GET /reports/"), where)
        self.assertTrue(msg.startswith("200 "), msg)
        self.assertIn("?year=2026&month=9", msg)
        self.client.post("/checklist/", {"action": "tick_account", "pk": "999999",
                                         "day": "2026-11-30"})
        where, msg = self.lines()[-1]
        self.assertTrue(where.endswith("POST /checklist/"), where)
        self.assertIn("404", msg)
        self.assertIn("action=tick_account", msg)
        self.assertNotIn("999999", msg)

    def test_no_typed_values_and_no_noise(self):
        self.client.force_login(self.me)
        self.client.post("/add/", {"direction": "out", "amount": "123.45",
                                   "description": "Secret dinner"})
        self.assertNotIn("123.45", self.lines()[-1][1])
        self.assertNotIn("Secret", self.lines()[-1][1])
        n = len(self.keep.records)
        self.client.get("/sw.js")
        self.client.get("/login/", REMOTE_ADDR="127.0.0.1", HTTP_USER_AGENT="Python-urllib/3.13")
        self.assertEqual(len(self.keep.records), n)

    def test_slow_page_is_a_warning(self):
        keep = _Keep()
        logging.getLogger("ledger.slow").addHandler(keep)
        try:
            self.client.force_login(self.me)
            with mock.patch.object(logs, "SLOW_MS", 0):
                self.client.get("/reports/")
            self.assertEqual(keep.records[-1].levelname, "WARNING")
        finally:
            logging.getLogger("ledger.slow").removeHandler(keep)
