"""Checks of the whole app: every page opens for every user (without leaking
hidden data), the self-check (check_health), the maintenance commands
(backup_db, fetch_prices, build_language) and the project files that the
deploy needs (translations complete, Unix line endings).
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta
from decimal import Decimal as D
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from . import health
from .management.commands.seed_categories import seed
from .models import (Account, Asset, Category, FxRate, ImportBatch, Instrument, Price,
                     Profile, Trade, Transaction)

User = get_user_model()
ROOT = Path(settings.BASE_DIR)


class TempDataDir:
    """DATA_DIR and BACKUP_DIR in a temporary folder."""

    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp())
        self._override = override_settings(DATA_DIR=self.tmp, BACKUP_DIR=self.tmp / "backups")
        self._override.enable()

    def tearDown(self):
        self._override.disable()
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()


def household():
    """Two people, every kind of account, movements, an asset and a CFD."""
    seed()
    me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
    her = User.objects.create_user("partner", password="pw-test-123456")
    Profile.objects.filter(user=her).update(language="th", display_currency="THB")
    shared = Account.objects.create(name="Joint KBank", currency="THB", owner=her,
                                    visibility=Account.SHARED)
    mine = Account.objects.create(name="Fineco", currency="EUR", owner=me)
    secret = Account.objects.create(name="Secret stash", currency="EUR", owner=me,
                                    visibility=Account.HIDDEN)
    FxRate.objects.create(date=date(2026, 1, 2), base="EUR", quote="THB", rate=D("37.5"))
    FxRate.objects.create(date=date(2026, 1, 2), base="EUR", quote="USD", rate=D("1.10"))
    bar = Category.objects.get(name_en="Bar", parent__name_en="Out")
    today = timezone.localdate()
    for acc, amount, who, desc in ((shared, "-120", her, "กาแฟ"), (mine, "-3.50", me, "Caffè"),
                                   (secret, "-999", me, "Secret watch"),
                                   (mine, "2500", me, "Stipendio")):
        Transaction.objects.create(account=acc, date=today - timedelta(days=3),
                                   amount=D(amount), original_amount=D(amount),
                                   original_currency=acc.currency, description=desc,
                                   category=bar if D(amount) < 0 else None, created_by=who)
    Asset.objects.create(name="Scooter", owner=me, purchase_date=date(2025, 1, 1),
                         price=D("900"), first_year_rate=10, yearly_rate=10)
    Asset.objects.create(name="Hidden watch", owner=me, visibility=Account.HIDDEN,
                         purchase_date=date(2025, 1, 1), price=D("999"),
                         first_year_rate=0, yearly_rate=0)
    cfd = Instrument.objects.create(name="USA SP500", currency="USD", default_margin=D("5"),
                                    kind=Instrument.CFD, asset_class=Instrument.INDEX)
    Trade.objects.create(account=mine, instrument=cfd, date=date(2026, 1, 5), side="buy",
                         quantity=D("1"), price=D("6000"), fx_rate=D("1.10"),
                         counter_value_eur=D("5454.55"), margin_pct=D("5"))
    Price.objects.create(instrument=cfd, date=today - timedelta(days=1), close=D("6100"))
    ImportBatch.objects.create(account=mine, status=ImportBatch.PREVIEW, created_by=me)
    return me, her


class EveryPageTests(TestCase):
    """Every page of the menu, the settings pages and the pages of one object,
    for the admin and for the partner (as the self-check does on the Pi)."""

    def setUp(self):
        self.me, self.her = household()

    def test_every_page_opens_for_every_user(self):
        for user in (self.me, self.her):
            self.client.force_login(user)
            pages = health.pages_for(user)
            self.assertGreater(len(pages), 10 if user.is_staff else 8)
            for url, name in pages:
                with self.subTest(user=user.username, page=name):
                    resp = self.client.get(url)
                    self.assertIn(resp.status_code, (200, 302), f"{name}: {resp.status_code}")
                    if user == self.her and resp.status_code == 200:
                        body = resp.content.decode()
                        self.assertNotIn("Secret stash", body)
                        self.assertNotIn("Hidden watch", body)
                        self.assertNotIn("Secret watch", body)

    def test_admin_pages_are_not_for_the_partner(self):
        self.client.force_login(self.her)
        for name in ("review", "fees", "categories", "currencies", "languages", "users"):
            with self.subTest(page=name):
                self.assertIn(self.client.get(f"/{name}/" if name != "review" else "/review/")
                              .status_code, (302, 403, 404))

    def test_a_hidden_page_is_not_in_the_self_check_list(self):
        Profile.objects.filter(user=self.her).update(hidden_pages=["reports"])
        her = User.objects.get(pk=self.her.pk)            # fresh profile
        names = {name for _url, name in health.pages_for(her)}
        self.assertNotIn("reports", names)
        self.assertIn("transactions", names)


class HealthTests(TempDataDir, TestCase):
    def setUp(self):
        super().setUp()
        self.me, self.her = household()
        (self.tmp / "backups").mkdir()

    def backup(self, hours_old):
        f = self.tmp / "backups" / f"db-test-{hours_old}.sqlite3"
        f.write_bytes(b"x")
        t = time.time() - hours_old * 3600
        os.utime(f, (t, t))

    def test_all_fine(self):
        self.backup(2)
        (self.tmp / "offsite.json").write_text(json.dumps(
            {"at": timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": True}), encoding="utf-8")
        (self.tmp / "disk.json").write_text(json.dumps(
            {"at": timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "errors": 0,
             "readonly": False}), encoding="utf-8")
        FxRate.objects.create(date=timezone.localdate(), base="EUR", quote="USD", rate=D("1.1"))
        report = health.run()
        bad = [r for r in report["results"] if r["status"] != health.OK]
        self.assertEqual(bad, [])
        self.assertEqual(health.summary(), [])
        self.assertTrue((self.tmp / "health.json").exists())

    def test_old_backup_and_rates_are_reported(self):
        self.backup(60)
        with mock.patch("ledger.health.check_pages", return_value=(health.OK, "pages", {})):
            report = health.run()
        by_code = {r["code"]: r for r in report["results"]}
        self.assertEqual(by_code["backup_age"]["status"], health.PROBLEM)
        self.assertEqual(by_code["fx_age"]["status"], health.WARNING)
        lines = health.summary()
        self.assertTrue(any("60" in line for line in lines))

    def test_a_crashing_page_is_a_problem(self):
        self.backup(1)
        with mock.patch("ledger.reports.year_by_category", side_effect=RuntimeError("boom")),                 mock.patch("ledger.health.traceback.print_exc"):
            status, code, values = health.check_pages()
        self.assertEqual((status, code), (health.PROBLEM, "pages_broken"))
        self.assertIn("/reports/", values["pages"])

    def test_a_failing_check_does_not_stop_the_others(self):
        self.backup(1)
        with mock.patch("ledger.health.check_disk", side_effect=OSError("no disk")), \
                mock.patch("ledger.health.check_pages", return_value=(health.OK, "pages", {})):
            report = health.run()
        codes = [r["code"] for r in report["results"]]
        self.assertIn("check_failed", codes)
        self.assertIn("database", codes)

    def test_stale_report_is_reported(self):
        (self.tmp / "health.json").write_text(json.dumps({
            "checked_at": (timezone.now() - timedelta(days=5)).isoformat(), "results": []}))
        self.assertEqual(len(health.summary()), 1)

    def test_overview_shows_problems_to_the_admin_only(self):
        self.backup(80)
        with mock.patch("ledger.health.check_pages", return_value=(health.OK, "pages", {})):
            health.run()
        self.client.force_login(self.me)
        self.assertContains(self.client.get("/"), "health-list")
        self.client.force_login(self.her)
        self.assertNotContains(self.client.get("/"), "health-list")

    def test_command_fails_on_a_problem(self):
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command("check_health", "--no-pages", stdout=out)       # no backup at all
        self.assertIn("backup_missing", out.getvalue())
        self.backup(1)
        call_command("check_health", "--no-pages", stdout=StringIO())

    def test_command_log_is_in_english_after_opening_thai_pages(self):
        self.backup(1)
        out = StringIO()
        with mock.patch("ledger.health.check_translations",
                        return_value=(health.WARNING, "translations_waiting", {"n": 5})):
            call_command("check_health", stdout=out)
        self.assertIn("5 texts are waiting to be translated.", out.getvalue())


class CommandTests(TempDataDir, TestCase):
    def test_backup_db_copies_and_prunes(self):
        db = self.tmp / "source.sqlite3"
        import sqlite3
        con = sqlite3.connect(db)
        con.execute("create table t (x)")
        con.execute("insert into t values (42)")
        con.commit()
        con.close()
        backups = self.tmp / "backups"
        backups.mkdir()
        old = backups / "db-2000-01-01_0000.sqlite3"
        old.write_bytes(b"old")
        t = time.time() - 400 * 86400
        os.utime(old, (t, t))
        databases = {"default": {**settings.DATABASES["default"], "NAME": db}}
        with override_settings(DATABASES=databases, BACKUP_KEEP_DAYS=30):
            out = StringIO()
            call_command("backup_db", stdout=out)
        self.assertIn("removed 1 old", out.getvalue())
        [copy] = list(backups.glob("db-*.sqlite3"))
        con = sqlite3.connect(copy)
        self.assertEqual(con.execute("select x from t").fetchone()[0], 42)
        con.close()

    def test_fetch_prices_goes_on_after_a_failure(self):
        from . import prices
        a = mock.Mock(price_symbol="AAA")
        a.name = "A"
        b = mock.Mock(price_symbol="BBB")
        b.name = "B"
        with mock.patch("ledger.prices.instruments_to_update", return_value=[a, b]), \
                mock.patch("ledger.prices.update",
                           side_effect=[prices.PriceError("no data"), 3]) as update:
            out, err = StringIO(), StringIO()
            try:
                call_command("fetch_prices", stdout=out, stderr=err)
            except (CommandError, SystemExit):
                pass
        self.assertEqual(update.call_count, 2)
        self.assertIn("A: no data", err.getvalue())
        self.assertIn("B (BBB): 3 prices", out.getvalue())

    @mock.patch.dict("os.environ", {"AI_PROVIDER": "groq", "AI_API_KEY": "test-key-not-real",
                                    "TRANSLATE_URL": ""})
    def test_build_language_with_the_ai(self):
        from . import languages
        Category.objects.create(name_en="Food")
        languages.add("de")

        def fake(texts, code):
            return [f"DE {t}" for t in texts]

        out = StringIO()
        with mock.patch("ledger.ai.translate_app_texts", side_effect=fake):
            call_command("build_language", "--pending", stdout=out)
        self.assertIn("de:", out.getvalue())
        self.assertEqual(languages.added()[0]["status"], "ready")
        self.assertTrue((self.tmp / "locale/de/LC_MESSAGES/django.mo").exists())
        self.assertEqual(Category.objects.get(name_en="Food").names["de"], "DE Food")


class ProjectFileTests(TestCase):
    """What scripts/deploy.sh also checks, so a mistake shows up in the tests."""

    def test_every_text_is_translated(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "translations.py"),
                                 "--check"], capture_output=True, text=True,
                                encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(result.returncode, 0, result.stdout[-2000:])

    def test_files_run_on_the_pi_have_unix_line_endings(self):
        files = [ROOT / "Dockerfile", ROOT / "docker-compose.yml",
                 *sorted((ROOT / "scripts").glob("*.sh"))]
        for f in files:
            with self.subTest(file=f.name):
                self.assertNotIn(b"\r\n", f.read_bytes())

    def test_no_missing_migrations(self):
        out = StringIO()
        call_command("makemigrations", "ledger", "--check", "--dry-run", stdout=out)
