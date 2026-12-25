"""Voice / quick text rules (without AI) and home-screen widgets."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import voice, widgets
from .management.commands.seed_categories import seed
from .models import Account, Category, Transaction, WidgetKey

User = get_user_model()


class VoiceParseTests(TestCase):
    def setUp(self):
        seed()
        self.me = User.objects.create_user("alex", password="pw-test-123456")

    def parse(self, text):
        return voice.parse(text, self.me)

    def test_italian(self):
        r = self.parse("caffè 2,50 euro")
        self.assertEqual((r["amount"], r["currency"], r["direction"]), ("2.50", "EUR", "out"))
        self.assertEqual(r["description"], "Caffè")
        self.assertEqual(Category.objects.get(pk=r["category"]["id"]).name_en, "Bar")

    def test_thai(self):
        r = self.parse("กาแฟ 50 บาท")
        self.assertEqual((r["amount"], r["currency"]), ("50.00", "THB"))
        self.assertEqual(Category.objects.get(pk=r["category"]["id"]).name_en, "Bar")
        r = self.parse("ค่าแท็กซี่ ๑๒๐ บาท")                 # Thai digits
        self.assertEqual(r["amount"], "120.00")
        self.assertEqual(Category.objects.get(pk=r["category"]["id"]).name_en,
                         "Public transportation")

    def test_english_and_thousands(self):
        r = self.parse("groceries at 7-eleven 1.230 baht")
        self.assertEqual((r["amount"], r["currency"]), ("1230.00", "THB"))
        self.assertEqual(Category.objects.get(pk=r["category"]["id"]).name_en, "Groceries")

    def test_income(self):
        r = self.parse("stipendio 1500")
        self.assertEqual((r["direction"], r["amount"], r["currency"]), ("in", "1500.00", None))
        self.assertEqual(Category.objects.get(pk=r["category"]["id"]).name_en, "Salary")

    def test_history_wins(self):
        acc = Account.objects.create(name="Cash", currency="THB", owner=self.me)
        pet = Category.objects.get(name_en="Pet")
        Transaction.objects.create(account=acc, date=date(2026, 1, 1), amount=D("-100"),
                                   original_amount=D("-100"), original_currency="THB",
                                   description="Nami", category=pet, created_by=self.me)
        r = self.parse("Nami 300 baht")
        self.assertEqual(r["category"]["id"], pet.pk)

    def test_nothing_understood(self):
        r = self.parse("hello")
        self.assertIsNone(r["amount"])
        self.assertIsNone(r["category"])

    def test_endpoint_needs_login_and_post(self):
        url = reverse("add_parse")
        self.assertNotEqual(self.client.post(url, {"text": "caffè 2 euro"}).status_code, 200)
        self.client.login(username="alex", password="pw-test-123456")
        self.assertEqual(self.client.get(url).status_code, 405)
        resp = self.client.post(url, {"text": "caffè 2 euro"})
        self.assertEqual(resp.json()["items"][0]["amount"], "2.00")

    def test_add_page_has_the_box(self):
        self.client.login(username="alex", password="pw-test-123456")
        self.assertContains(self.client.get(reverse("add")), 'id="say-text"')


class WidgetTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        acc = Account.objects.create(name="Fineco", currency="EUR", owner=self.me,
                                     opening_balance=D("1000"))
        secret = Account.objects.create(name="Secret", currency="EUR", owner=self.me,
                                        visibility=Account.HIDDEN, opening_balance=D("5000"))
        self.assertTrue(acc and secret)

    def test_summary_with_header_key(self):
        _obj, raw = widgets.new_key(self.me, "iPhone")
        resp = self.client.get(reverse("api_summary"), headers={"Authorization": f"Bearer {raw}"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["net_worth"], "6000.00")
        self.assertIsNotNone(WidgetKey.objects.get().last_used)

    def test_partner_summary_excludes_hidden_account(self):
        _obj, raw = widgets.new_key(self.her, "Android")
        resp = self.client.get(reverse("api_summary"), {"key": raw})
        self.assertEqual(resp.json()["net_worth"], "1000.00")

    def test_bad_or_revoked_key(self):
        self.assertEqual(self.client.get(reverse("api_summary")).status_code, 401)
        self.assertEqual(self.client.get(reverse("api_summary"), {"key": "mk_nope"}).status_code, 401)
        obj, raw = widgets.new_key(self.me, "old")
        obj.delete()
        self.assertEqual(self.client.get(reverse("api_summary"), {"key": raw}).status_code, 401)

    def test_key_is_stored_only_as_hash(self):
        obj, raw = widgets.new_key(self.me, "x")
        self.assertNotIn(raw, obj.key_hash)
        self.assertEqual(len(obj.key_hash), 64)

    def test_create_and_revoke_from_profile(self):
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.post(reverse("profile"), {"new_key": "1", "key_name": "iPhone"})
        self.assertContains(resp, "mk_")
        key = WidgetKey.objects.get(user=self.me)
        self.client.post(reverse("profile"), {"revoke_key": key.pk})
        self.assertFalse(WidgetKey.objects.exists())

    def test_cannot_revoke_someone_elses_key(self):
        obj, _raw = widgets.new_key(self.me, "mine")
        self.client.login(username="partner", password="pw-test-123456")
        self.client.post(reverse("profile"), {"revoke_key": obj.pk})
        self.assertTrue(WidgetKey.objects.filter(pk=obj.pk).exists())
