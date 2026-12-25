"""Edit page: "Show all" under the earlier movements with the same bank text."""

from datetime import date, timedelta
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import suggest
from .models import Account, Category, Transaction

User = get_user_model()
LOTUS = "Payment K PLUS Paid for Ref X9011 CP AXTRA PUBLIC COMPANY LIMITED (HEAD"


class EarlierAllTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.me)
        self.scb = Account.objects.create(name="SCB", currency="THB", owner=self.me)
        food = Category.objects.create(name_en="Food")
        self.groceries = Category.objects.create(name_en="Groceries", parent=food)
        self.client.login(username="alex", password="pw-test-123456")

    def bank(self, d, account=None, category=None, description=LOTUS):
        return Transaction.objects.create(
            account=account or self.kbank, date=d, amount=D("-300"), original_amount=D("-300"),
            original_currency="THB", description=description, bank_description=LOTUS,
            category=category, created_by=self.me)

    def page(self, tx, query=""):
        return self.client.get(reverse("transaction_edit", args=[tx.pk]) + query).content.decode()

    def test_more_than_five_shows_the_link_and_all_on_click(self):
        tx = self.bank(date(2026, 1, 1))
        start = date(2026, 2, 1)
        older = [self.bank(start + timedelta(days=i), category=self.groceries,
                           description="Groceries – Lotus") for i in range(8)]
        self.bank(date(2026, 3, 1))                          # no category: nothing to learn
        self.bank(date(2026, 3, 2), account=self.scb, category=self.groceries)   # other account
        page = self.page(tx)
        self.assertIn("See 8 earlier ones like this", page)
        self.assertIn("Show all 8", page)
        self.assertEqual(page.count('class="earlier-open"'), suggest.MAX_EARLIER)
        page = self.page(tx, "?panel=1&next=/review/")
        self.assertIn("panel=1", page.split("Show all 8")[0].rsplit("href=", 1)[1])
        page = self.page(tx, "?earlier=all")
        self.assertEqual(page.count('class="earlier-open"'), 8)
        self.assertNotIn("Show all", page)
        for t in older:
            self.assertIn(reverse("transaction_edit", args=[t.pk]), page)

    def test_five_or_fewer_no_link(self):
        tx = self.bank(date(2026, 1, 1))
        for i in range(3):
            self.bank(date(2026, 2, 1 + i), category=self.groceries)
        page = self.page(tx)
        self.assertEqual(page.count('class="earlier-open"'), 3)
        self.assertNotIn("Show all", page)

    def test_only_on_another_account_all_of_them(self):
        tx = self.bank(date(2026, 1, 1))
        for i in range(7):
            self.bank(date(2026, 2, 1 + i), account=self.scb, category=self.groceries)
        like = suggest.like_before(self.me, [tx])[tx.pk]
        self.assertTrue(like.other_account)
        self.assertEqual(like.total, 7)
        self.assertEqual(len(suggest.all_earlier(self.me, tx, like.other_account)), 7)
        self.assertEqual(self.page(tx, "?earlier=all").count('class="earlier-open"'), 7)


class AccountNumberKeyTests(TestCase):
    """Krungsri: two accounts of the same person differ only in the masked
    account number; they are not the same movement. Long reference numbers
    still are left out."""

    def test_masked_account_numbers_differ(self):
        a = suggest.text_key("Transfer Withd... MOBILE KBANK MS. ANNA C... To Acc No. : X111111")
        b = suggest.text_key("Transfer Withd... MOBILE KBANK MS. ANNA C... To Acc No. : X222222")
        self.assertNotEqual(a, b)
        self.assertEqual(a, suggest.text_key(
            "Transfer Withd... MOBILE KBANK MS. ANNA C... To Acc No. : X111111"))

    def test_long_references_still_left_out(self):
        self.assertEqual(suggest.text_key("SMOOTHIE CORNER 1234567890"),
                         suggest.text_key("SMOOTHIE CORNER 9876543210"))
