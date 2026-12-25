"""Translations, added languages and corrections, managed currencies."""

import json
import shutil
import tempfile
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from . import access, currencies, languages, translate
from .models import (Account, Category, Currency, FxRate, Profile, SiteSettings,
                     TextTranslation, Transaction)

User = get_user_model()


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def fake_translator(url, json=None, timeout=None, **kw):
    """Thai text -> '[target] text'; English text marked as English."""
    q, target = json["q"], json["target"]
    source = "th" if any("฀" <= ch <= "๿" for ch in q) else "en"
    out = q if source == target else f"[{target}] {q}"
    return FakeResponse({"translatedText": out, "detectedLanguage": {"language": source}})


@mock.patch.dict("os.environ", {"TRANSLATE_URL": "http://translator", "AI_PROVIDER": ""})
class TranslationTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        Profile.objects.filter(user=self.me).update(language="it")
        Profile.objects.filter(user=self.her).update(language="th")
        self.acc = Account.objects.create(name="Joint", currency="THB", owner=self.me,
                                          visibility=Account.SHARED)

    def test_text_is_translated_once_per_language(self):
        with mock.patch("ledger.translate.requests.post", side_effect=fake_translator) as post:
            self.assertEqual(translate.ensure("ข้าวมันไก่", "th"), 2)
            self.assertEqual(translate.ensure("ข้าวมันไก่", "th"), 0)
        self.assertEqual(post.call_count, 2)   # it + th: the languages in use
        self.assertEqual(translate.lookup(["ข้าวมันไก่"], "it"), {"ข้าวมันไก่": "[it] ข้าวมันไก่"})
        # The Thai reader sees the original: no translation for the same language.
        self.assertEqual(translate.lookup(["ข้าวมันไก่"], "th"), {})

    def test_service_down_changes_nothing(self):
        import requests
        with mock.patch("ledger.translate.requests.post",
                        side_effect=requests.ConnectionError("down")):
            self.assertEqual(translate.ensure("ข้าวมันไก่"), 0)
        self.assertFalse(TextTranslation.objects.exists())

    def test_italian_reader_sees_the_thai_movement_translated(self):
        Transaction.objects.create(account=self.acc, date=date(2026, 11, 1), amount=D("-60"),
                                   original_amount=D("-60"), original_currency="THB",
                                   description="ข้าวมันไก่", created_by=self.her)
        with mock.patch("ledger.translate.requests.post", side_effect=fake_translator):
            translate.ensure("ข้าวมันไก่", "th")
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("transactions"))
        self.assertContains(resp, "[it] ข้าวมันไก่")
        self.assertContains(resp, 'title="ข้าวมันไก่"')          # original on hover / tap
        self.client.login(username="partner", password="pw-test-123456")
        self.assertNotContains(self.client.get(reverse("transactions")), "[th]")

    def test_catch_up_command(self):
        Transaction.objects.create(account=self.acc, date=date(2026, 11, 1), amount=D("-60"),
                                   original_amount=D("-60"), original_currency="THB",
                                   description="กาแฟ", created_by=self.her)
        from io import StringIO

        from django.core.management import call_command
        with mock.patch("ledger.translate.requests.post", side_effect=fake_translator):
            out = StringIO()
            call_command("translate_texts", stdout=out)
        self.assertIn("2 translations added", out.getvalue())

    def bank_tx(self):
        # A described movement whose bank text is Thai (like a K PLUS payment).
        return Transaction.objects.create(
            account=self.acc, date=date(2026, 11, 1), amount=D("-60"), original_amount=D("-60"),
            original_currency="THB", description="Villa Market",
            bank_description="Payment วิลล่า มาร์เก็ท", created_by=self.me)

    def test_bank_text_is_translated_too(self):
        tx = self.bank_tx()
        with mock.patch("ledger.translate.requests.post", side_effect=fake_translator):
            translate.ensure("Payment วิลล่า มาร์เก็ท")
        User.objects.filter(pk=self.me.pk).update(is_staff=True)
        Profile.objects.filter(user=self.me).update(columns={"review": {"bank": True}})
        self.client.login(username="alex", password="pw-test-123456")
        with mock.patch("ledger.translate.ensure_later"):
            resp = self.client.get(reverse("review"))
            self.assertContains(resp, "[it] Payment วิลล่า มาร์เก็ท")
            self.assertContains(resp, 'title="Payment วิลล่า มาร์เก็ท"')     # the original
            detail = self.client.get(reverse("transaction_detail", args=[tx.pk]))
        self.assertContains(detail, "[it] Payment วิลล่า มาร์เก็ท")
        self.assertContains(detail, "Payment วิลล่า มาร์เก็ท</div>")          # Original: …
        with mock.patch("ledger.translate.ensure_later"):
            edit = self.client.get(reverse("transaction_edit", args=[tx.pk]))
        self.assertContains(edit, "[it] Payment วิลล่า มาร์เก็ท<br>")

    def test_bank_text_waits_after_descriptions_in_the_nightly_job(self):
        self.bank_tx()
        from io import StringIO

        from django.core.management import call_command
        asked = []

        def record(url, json=None, **kw):
            asked.append(json["q"])
            return fake_translator(url, json=json, **kw)
        with mock.patch("ledger.translate.requests.post", side_effect=record):
            call_command("translate_texts", stdout=StringIO())
        self.assertEqual(list(dict.fromkeys(asked)), ["Villa Market", "Payment วิลล่า มาร์เก็ท"])

    def test_page_asks_once_for_its_bank_texts(self):
        from django.core.cache import cache
        cache.clear()
        tx = self.bank_tx()
        with mock.patch("ledger.translate.ensure_later") as later:
            translate.ensure_shown([tx])
            translate.ensure_shown([tx])                 # looked at again: not asked twice
        later.assert_called_once_with("Payment วิลล่า มาร์เก็ท")


class LanguageBuildTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.override = override_settings(DATA_DIR=Path(self.tmp))
        self.override.enable()
        Category.objects.create(name_en="Food")

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_placeholders_survive(self):
        text, found = languages._protect("%(n)s movements confirmed, 100%%")
        self.assertNotIn("%", text)
        self.assertEqual(languages._restore(text.replace("movements", "Bewegungen"), found),
                         "%(n)s Bewegungen confirmed, 100%%")
        # A translator that drops a placeholder is refused (the English stays).
        self.assertIsNone(languages._restore("Bewegungen", found))

    def test_build_and_correct(self):
        languages.add("de")
        self.assertEqual(languages.added()[0]["status"], "waiting")
        with mock.patch("ledger.languages.machine", side_effect=lambda t, c: f"DE {t}"):
            done, failed = languages.build("de", log=lambda *_: None)
        self.assertGreater(done, 300)
        self.assertEqual(failed, 0)
        self.assertTrue((Path(self.tmp) / "locale/de/LC_MESSAGES/django.mo").exists())
        self.assertEqual(languages.added()[0]["status"], "ready")
        self.assertEqual(Category.objects.get(name_en="Food").names["de"], "DE Food")
        with mock.patch("ledger.languages.reload_texts"):
            languages.correct("de", {"Saved.": "Gespeichert.",
                                     "%(n)s movements confirmed.": "kaputt"})
        texts = dict(languages.catalogue("de"))
        self.assertEqual(texts["Saved."], "Gespeichert.")
        self.assertNotEqual(texts["%(n)s movements confirmed."], "kaputt")

    def test_category_name_in_added_language(self):
        from django.utils import translation
        food = Category.objects.get(name_en="Food")
        food.names = {"de": "Essen"}
        food.save()
        with translation.override("de"):
            self.assertEqual(food.name, "Essen")
        with translation.override("fr"):
            self.assertEqual(food.name, "Food")


class AdminPagesTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.client.login(username="alex", password="pw-test-123456")

    def test_add_ecb_currency_and_manual_one(self):
        with mock.patch("ledger.currencies.ecb_currencies", return_value={"GBP": "British pound"}), \
             mock.patch("ledger.views.threading", create=True), \
             mock.patch("threading.Thread") as thread:
            self.client.post(reverse("currencies"), {"action": "add", "code": "gbp"})
            self.client.post(reverse("currencies"), {"action": "add", "code": "VND"})
        gbp, vnd = Currency.objects.get(code="GBP"), Currency.objects.get(code="VND")
        self.assertEqual((gbp.name, gbp.ecb, vnd.ecb), ("British pound", True, False))
        thread.assert_called_once()                       # GBP history download
        self.client.post(reverse("currencies"), {"action": "rate", "code": "VND",
                                                 "date": "2026-11-01", "rate": "27500"})
        self.assertEqual(FxRate.objects.get(quote="VND").rate, D("27500"))
        self.assertIn("VND", currencies.codes())
        self.assertContains(self.client.get(reverse("add")), '<option value="VND"')

    def test_fetch_fx_loads_history_of_a_new_currency(self):
        Currency.objects.create(code="GBP", name="Pound")
        payload = {"rates": {"2026-11-02": {"GBP": 0.85}}}
        with mock.patch("ledger.currencies.requests.get",
                        return_value=FakeResponse(payload)) as get:
            from io import StringIO

            from django.core.management import call_command
            call_command("fetch_fx", stdout=StringIO())
        urls = [c.args[0] for c in get.call_args_list]
        self.assertTrue(any("2018-01-01.." in u for u in urls))   # whole history
        self.assertTrue(FxRate.objects.filter(quote="GBP").exists())

    def test_menu_order_and_phone_bar(self):
        order = ["reports", "home", "transactions"] + [k for k in access.NAV
                                                       if k not in ("reports", "home", "transactions")]
        data = {"form": "menu", "order": order, "phone_reports": "1", "phone_home": "1",
                "phone_net_worth": "1", "phone_profile": "1"}
        self.client.post(reverse("users"), data)
        site = SiteSettings.get()
        self.assertEqual(site.nav_order[:3], ["reports", "home", "transactions"])
        self.assertEqual(site.mobile_tabs, ["reports", "home", "net_worth", "profile"])
        html = self.client.get(reverse("profile")).content.decode()
        self.assertLess(html.index('href="/reports/"'), html.index('href="/transactions/"'))
        # Five entries do not fit in the bar.
        data["phone_fire"] = "1"
        self.client.post(reverse("users"), data)
        self.assertEqual(len(SiteSettings.get().mobile_tabs), 4)

    def test_admin_pages_are_admin_only(self):
        self.client.login(username="partner", password="pw-test-123456")
        for name in ("currencies", "languages"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 404, name)

    def test_languages_page(self):
        self.assertEqual(self.client.get(reverse("languages")).status_code, 200)
        self.assertEqual(self.client.get(reverse("language_texts", args=["it"])).status_code, 200)

    def test_category_picker_data(self):
        food = Category.objects.create(name_en="Food", name_it="Cibo", name_th="อาหาร")
        Category.objects.create(name_en="Bakery", parent=food)    # empty generals are hidden
        resp = self.client.get(reverse("add"))
        data = json.loads(resp.context and resp.content.decode().split(
            'id="picker-categories" type="application/json">')[1].split("</script>")[0])
        food = next(c for c in data if c["name"] == "Food")
        self.assertIn("อาหาร", food["search"])
