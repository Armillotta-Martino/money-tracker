"""data_stamp(): the key of everything kept between page views (suggestions
from earlier movements, transfer pairs) must change with every change and
never come back to an earlier value, or an old list is shown again."""

import tempfile
import time
from datetime import date, timedelta
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Account, Category, Transaction
from .transfers import data_stamp

User = get_user_model()
TEXT = "Transfer Withdrawal K PLUS To KTB X9012 KTB G-WALL+"


class StampTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.me)
        self.food = Category.objects.create(name_en="Food")
        self.rows = [Transaction.objects.create(account=self.kbank, date=date(2026, 12, d),
                                                amount=D("-70"), original_amount=D("-70"),
                                                original_currency="THB", bank_description=TEXT,
                                                created_by=self.me)
                     for d in (5, 6, 8, 12)]

    def test_file_cache_stamp_does_not_come_back_after_five_minutes(self):
        """The file cache's incr() gave the counter a 5-minute expiry: then it
        was 0 again and the stamp of an earlier moment came back."""
        with tempfile.TemporaryDirectory() as folder, override_settings(CACHES={"default": {
                "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
                "LOCATION": folder}}):
            seen = {data_stamp()}
            for tx in self.rows[:3]:
                tx.description = "Lunch"
                tx.save()
                seen.add(data_stamp())
            self.assertEqual(len(seen), 4)
            last = data_stamp()
            with mock.patch("time.time", return_value=time.time() + 3600):
                self.assertEqual(data_stamp(), last)

    def test_bulk_confirm_changes_the_stamp(self):
        self.client.login(username="alex", password="pw-test-123456")
        before = data_stamp()
        self.client.post(reverse("review"), {"confirm_page": "1",
                                             "ids": [t.pk for t in self.rows]})
        self.assertEqual(Transaction.objects.filter(confirmed=True).count(), 4)
        self.assertNotEqual(data_stamp(), before)

    def test_edit_shows_the_newest_earlier_one_after_a_change(self):
        """The case from the Pi: the newest movement got a description and a
        category, and the edit page of an older one still listed it without."""
        self.client.login(username="alex", password="pw-test-123456")
        page = reverse("transaction_edit", args=[self.rows[2].pk])
        self.rows[0].category = self.food
        self.rows[0].save()
        self.client.get(page)                     # the earlier list is kept now
        newest = self.rows[3]
        newest.description, newest.category = "Lunch at work", self.food
        newest.save()
        self.assertContains(self.client.get(page), "Lunch at work")

    def test_bulk_confirm_ticked_and_unconfirm_change_the_stamp(self):
        self.client.login(username="alex", password="pw-test-123456")
        before = data_stamp()
        self.client.post(reverse("review"), {"confirm_picked": "1", "pick": [self.rows[0].pk]})
        after_confirm = data_stamp()
        self.assertNotEqual(after_confirm, before)
        self.client.post(reverse("review"), {"unconfirm": "1", "pick": [self.rows[0].pk]})
        self.assertNotEqual(data_stamp(), after_confirm)

    def test_moving_a_deleted_category_changes_the_stamp(self):
        self.client.login(username="alex", password="pw-test-123456")
        Category.objects.filter(pk=self.food.pk).update(parent=Category.objects.create(name_en="All"))
        gone = Category.objects.create(name_en="Old", parent=self.food.parent)
        Transaction.objects.filter(pk=self.rows[0].pk).update(category=gone)
        before = data_stamp()
        self.client.post(reverse("category_edit", args=[gone.pk]), {"action": "delete", "move_to": self.food.pk})
        self.assertEqual(Transaction.objects.get(pk=self.rows[0].pk).category_id, self.food.pk)
        self.assertNotEqual(data_stamp(), before)
