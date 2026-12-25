"""Tags on movements: editing, filters, totals, a trip by dates, Review."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import tags
from .models import Account, Category, Tag, Transaction

User = get_user_model()


class TagTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.thb = Account.objects.create(name="KBank", currency="THB", owner=self.me,
                                          visibility=Account.SHARED)
        self.secret = Account.objects.create(name="Secret", currency="THB", owner=self.me,
                                             visibility=Account.HIDDEN)
        food = Category.objects.create(name_en="Food")
        self.rest = Category.objects.create(name_en="Restaurants", parent=food)
        banks = Category.objects.create(name_en="Banks", is_internal_transfer=True)
        self.move = Category.objects.create(name_en="Movement", parent=banks)
        from .models import Profile
        Profile.objects.filter(user__in=[self.me, self.her]).update(display_currency="THB")
        self.client.login(username="alex", password="pw-test-123456")

    def tx(self, d, amount, category=None, account=None, text="x"):
        account = account or self.thb
        return Transaction.objects.create(account=account, date=d, amount=D(amount),
                                          original_amount=D(amount), original_currency="THB",
                                          category=category, description=text, created_by=self.me)

    def test_names_ignore_case_and_commas(self):
        found = tags.parse("Thailand, thailand ; Trip 2026,  ", self.me)
        self.assertEqual([t.name for t in found], ["Thailand", "Trip 2026"])
        self.assertEqual(Tag.objects.count(), 2)

    def test_edit_page_sets_tags(self):
        t = self.tx(date(2026, 11, 3), "-300", self.rest)
        resp = self.client.post(reverse("transaction_edit", args=[t.pk]), {
            "direction": "out", "amount_abs": "300", "date": "2026-11-03", "account": self.thb.pk,
            "description": "x", "category": self.rest.pk, "original_currency": "THB",
            "note": "", "who": "", "tags_text": "Australia, Trip"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(sorted(t.tags.values_list("name", flat=True)), ["Australia", "Trip"])
        page = self.client.get(reverse("transaction_edit", args=[t.pk]))
        self.assertContains(page, 'value="Australia, Trip"')
        self.assertContains(self.client.get(reverse("transactions")), "#Australia")

    def test_filter_and_total(self):
        au = tags.get_or_create("Australia")
        th = tags.get_or_create("Thailand")
        a = self.tx(date(2027, 1, 5), "-1000", self.rest)
        b = self.tx(date(2027, 1, 6), "-500")
        c = self.tx(date(2027, 1, 7), "-200", self.rest)
        a.tags.add(au, th)              # two tags: still counted once
        b.tags.add(au)
        c.tags.add(th)
        resp = self.client.get(reverse("transactions"), {"tag": [au.pk, th.pk]})
        self.assertEqual(resp.context["page"].paginator.count, 3)
        resp = self.client.get(reverse("transactions"), {"tag": au.pk, "currency": "THB"})
        self.assertEqual(resp.context["totals"].spending, D("1500"))
        resp = self.client.get(reverse("transactions"), {"tag": au.pk, "not_tag": th.pk})
        self.assertEqual([t.pk for t in resp.context["page"]], [b.pk])
        untagged = self.tx(date(2027, 1, 8), "-1")
        resp = self.client.get(reverse("transactions"), {"tag": "none"})
        self.assertEqual([t.pk for t in resp.context["page"]], [untagged.pk])

    def test_tag_a_trip_by_dates(self):
        au = tags.get_or_create("Australia")
        inside = self.tx(date(2027, 1, 5), "-1000", self.rest)
        self.tx(date(2027, 1, 6), "-5000", self.move)            # a transfer: left out
        self.tx(date(2027, 2, 1), "-80", self.rest)              # after the trip
        other = self.tx(date(2027, 1, 7), "-30", self.rest, account=self.secret)
        self.client.post(reverse("tag_edit", args=[au.pk]), {
            "action": "range", "date_from": "2027-01-01", "date_to": "2027-01-31",
            "accounts": [self.thb.pk]})
        self.assertEqual(list(au.transactions.all()), [inside])
        self.assertNotIn(au, other.tags.all())
        page = self.client.get(reverse("tag_edit", args=[au.pk]))
        self.assertEqual(page.context["total"].spending, D("1000"))
        self.assertEqual(page.context["top"][0][0], self.rest.parent)
        self.assertContains(self.client.get(reverse("tags")), "Australia")

    def test_hidden_movements_do_not_count_for_others(self):
        au = tags.get_or_create("Australia")
        self.tx(date(2027, 1, 5), "-1000", self.rest, account=self.secret).tags.add(au)
        self.tx(date(2027, 1, 5), "-10", self.rest).tags.add(au)
        self.client.login(username="partner", password="pw-test-123456")
        page = self.client.get(reverse("tag_edit", args=[au.pk]))
        self.assertEqual(page.context["total"].spending, D("10"))

    def test_rename_merges_and_delete(self):
        a, b = tags.get_or_create("Oz"), tags.get_or_create("Australia")
        t = self.tx(date(2027, 1, 5), "-10")
        t.tags.add(a)
        self.client.post(reverse("tag_edit", args=[a.pk]), {"action": "rename", "name": "australia"})
        self.assertEqual(list(t.tags.all()), [b])
        self.client.post(reverse("tag_edit", args=[b.pk]), {"action": "delete"})
        self.assertFalse(Tag.objects.exists())
        self.assertTrue(Transaction.objects.filter(pk=t.pk).exists())

    def test_review_adds_a_tag_to_all_matching(self):
        x = self.tx(date(2027, 1, 5), "-10", self.rest, text="PROMPTPAY a")
        y = self.tx(date(2027, 1, 6), "-20", self.rest, text="PROMPTPAY b")
        z = self.tx(date(2027, 1, 7), "-30", self.rest, text="other")
        self.client.post(reverse("review") + "?q=PROMPTPAY",
                         {"bulk_apply": "1", "all_matching": "1", "bulk_tag": "Chiangmai"})
        tag = Tag.objects.get(name="Chiangmai")
        self.assertEqual(set(tag.transactions.all()), {x, y})
        self.client.post(reverse("review"), {"bulk_apply": "1", "pick": [z.pk], "bulk_tag": "chiangmai"})
        self.assertEqual(tag.transactions.count(), 3)
        self.assertEqual(Tag.objects.count(), 1)


class TagRightsTests(TagTests):
    """Tags are shared: the other user sees only the tags of movements she can
    see (or hers), and changes only the tags she made."""

    def test_hidden_tags_are_not_listed_and_not_hers_to_change(self):
        trip = tags.get_or_create("Trip", self.me)
        secret = tags.get_or_create("Secret project", self.me)
        tags.add(trip, Transaction.objects.filter(pk=self.tx(date(2026, 11, 3), "-300", self.rest).pk))
        tags.add(secret, Transaction.objects.filter(
            pk=self.tx(date(2026, 11, 3), "-900", self.rest, account=self.secret).pk))
        self.assertEqual(list(tags.visible(self.her)), [trip])
        self.client.login(username="partner", password="pw-test-123456")
        page = self.client.get(reverse("tags")).content.decode()
        self.assertIn("Trip", page)
        self.assertNotIn("Secret project", page)
        self.assertEqual(self.client.get(reverse("tag_edit", args=[secret.pk])).status_code, 404)
        self.assertNotIn('value="delete"', self.client.get(reverse("tag_edit", args=[trip.pk]))
                         .content.decode())
        for action in ({"action": "delete"}, {"action": "rename", "name": "Other"}):
            resp = self.client.post(reverse("tag_edit", args=[trip.pk]), action)
            self.assertEqual(resp.status_code, 404)
        self.assertTrue(Tag.objects.filter(name="Trip").exists())

    def test_she_changes_her_own_tags(self):
        self.client.login(username="partner", password="pw-test-123456")
        mine = tags.get_or_create("Gifts", self.her)
        self.assertIn(mine, tags.visible(self.her))
        self.client.post(reverse("tag_edit", args=[mine.pk]), {"action": "rename", "name": "Presents"})
        mine.refresh_from_db()
        self.assertEqual(mine.name, "Presents")
