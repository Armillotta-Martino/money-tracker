"""Review: "Who spent it" for several movements at once (the bar under the table)."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Account, Transaction

User = get_user_model()


class BulkWhoTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.thb = Account.objects.create(name="KBank", currency="THB", owner=self.me,
                                          visibility=Account.SHARED)
        self.client.login(username="alex", password="pw-test-123456")

    def tx(self, text="x"):
        return Transaction.objects.create(account=self.thb, date=date(2026, 11, 3), amount=D("-100"),
                                          original_amount=D("-100"), original_currency="THB",
                                          description=text, created_by=self.me)

    def who(self, t):
        t.refresh_from_db()
        return t.spent_by_id, t.shared_expense

    def test_ticked_ones_get_the_person_then_shared_then_owner(self):
        a, b, c = self.tx(), self.tx(), self.tx()
        url = reverse("review")
        self.client.post(url, {"bulk_apply": "1", "pick": [a.pk, b.pk], "bulk_who": f"u{self.her.pk}"})
        self.assertEqual([self.who(a), self.who(b), self.who(c)],
                         [(self.her.pk, False), (self.her.pk, False), (None, False)])
        self.client.post(url, {"bulk_apply": "1", "pick": [a.pk], "bulk_who": "shared"})
        self.assertEqual(self.who(a), (None, True))
        # Back to the owner: stored as empty, as on the edit page; naming the
        # owner is the same thing.
        self.client.post(url, {"bulk_apply": "1", "pick": [a.pk], "bulk_who": "owner"})
        self.client.post(url, {"bulk_apply": "1", "pick": [b.pk], "bulk_who": f"u{self.me.pk}"})
        self.assertEqual([self.who(a), self.who(b)], [(None, False), (None, False)])

    def test_all_matching_the_filters(self):
        x, y, z = self.tx("GRAB a"), self.tx("GRAB b"), self.tx("other")
        self.client.post(reverse("review") + "?q=GRAB",
                         {"bulk_apply": "1", "all_matching": "1", "bulk_who": f"u{self.her.pk}"})
        self.assertEqual([self.who(x)[0], self.who(y)[0], self.who(z)[0]],
                         [self.her.pk, self.her.pk, None])

    def test_nothing_chosen_or_unknown_person_changes_nothing(self):
        a = self.tx()
        for who in ("", "u999999", "nobody"):
            self.client.post(reverse("review"), {"bulk_apply": "1", "pick": [a.pk], "bulk_who": who})
            self.assertEqual(self.who(a), (None, False))

    def test_the_bar_offers_the_people(self):
        self.tx()
        html = self.client.get(reverse("review")).content.decode()
        self.assertIn('name="bulk_who"', html)
        self.assertIn(f'value="u{self.her.pk}"', html)
        self.assertIn('value="shared"', html)
