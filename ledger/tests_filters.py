"""The filters of Transactions and Review (movement_filters.py)."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Account, Category, ImportBatch, Transaction

User = get_user_model()


class FilterTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.thb = Account.objects.create(name="KBank", currency="THB", owner=self.me,
                                          visibility=Account.SHARED)
        self.eur = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        food = Category.objects.create(name_en="Food")
        self.food = food
        self.rest = Category.objects.create(name_en="Restaurants", parent=food)
        self.market = Category.objects.create(name_en="Market", parent=food)
        home = Category.objects.create(name_en="Home")
        self.rent = Category.objects.create(name_en="Rent", parent=home)
        batch = ImportBatch.objects.create(account=self.thb, parser="kbank_pdf", filename="s.pdf",
                                           file_sha256="x", status="confirmed", created_by=self.me)
        self.rows = {
            "noodles": self.tx(self.thb, "-80", self.rest, batch=batch),
            "market": self.tx(self.thb, "-1200", self.market, note="weekly shop"),
            "rent": self.tx(self.thb, "-15000", self.rent, batch=batch),
            "refund": self.tx(self.thb, "500", self.rest),
            "mystery": self.tx(self.thb, "-640", None, batch=batch),
            "pizza": self.tx(self.eur, "-25", self.rest, source="sheets:2025:Mar:1"),
        }
        self.client.login(username="alex", password="pw-test-123456")

    def tx(self, account, amount, category, batch=None, note="", source=""):
        name = f"t{Transaction.objects.count()}"
        return Transaction.objects.create(
            account=account, date=date(2026, 11, 10), amount=D(amount), original_amount=D(amount),
            original_currency=account.currency, category=category, description=name,
            import_batch=batch, note=note, source=source, created_by=self.me)

    def found(self, url_name="transactions", **params):
        resp = self.client.get(reverse(url_name), params)
        self.assertEqual(resp.status_code, 200)
        ids = {t.pk for t in resp.context["page"].object_list}
        return {k for k, t in self.rows.items() if t.pk in ids}

    def test_categories_several_and_general(self):
        self.assertEqual(self.found(category=[self.food.pk]),
                         {"noodles", "market", "refund", "pizza"})
        self.assertEqual(self.found(category=[self.rent.pk, "none"]), {"rent", "mystery"})

    def test_leave_out_categories(self):
        self.assertEqual(self.found(not_category=[self.food.pk, "none"]), {"rent"})
        self.assertEqual(self.found(category=[self.food.pk], not_category=[self.rest.pk]),
                         {"market"})

    def test_amount_range_without_sign(self):
        self.assertEqual(self.found(min="500", max="1,200"), {"market", "refund", "mystery"})
        self.assertEqual(self.found(min="1000"), {"market", "rent"})
        self.assertEqual(self.found(max="80"), {"noodles", "pizza"})
        self.assertEqual(self.found(max="80", currency="THB"), {"noodles"})
        self.assertEqual(len(self.found(min="abc")), 6)              # nonsense is ignored

    def test_accounts_origin_note_type(self):
        self.assertEqual(self.found(account=[self.eur.pk]), {"pizza"})
        self.assertEqual(len(self.found(account=[self.eur.pk, self.thb.pk])), 6)
        self.assertEqual(self.found(origin="imported"), {"noodles", "rent", "mystery"})
        self.assertEqual(self.found(origin="sheets"), {"pizza"})
        self.assertEqual(self.found(origin="hand"), {"market", "refund"})
        self.assertEqual(self.found(note="yes"), {"market"})
        self.assertEqual(self.found(type="in"), {"refund"})

    def test_review_has_the_same_filters(self):
        self.assertEqual(self.found("review", category=[self.food.pk], min="100", currency="THB"),
                         {"market", "refund"})
        page = self.client.get(reverse("review"), {"not_category": [self.rest.pk]})
        self.assertContains(page, "Leave out these categories")
        self.assertContains(page, 'name="not_category" value="%s"' % self.rest.pk)

    def test_old_links_still_work(self):
        self.assertEqual(self.found(category="none"), {"mystery"})
        page = self.client.get(reverse("transactions"), {"account": self.eur.pk})
        self.assertEqual(page.context["account"], self.eur)          # its settings button

    def test_set_category_for_everything_matching(self):
        # Review, 1 row per page: change all the matching ones, not only this page.
        self.client.get(reverse("review"), {"size": "25"})
        self.client.post(reverse("review") + f"?category={self.rest.pk}&currency=THB&type=out",
                         {"bulk_apply": "1", "all_matching": "1",
                          "bulk_category": self.market.pk})
        for key in ("noodles",):
            self.rows[key].refresh_from_db()
            self.assertEqual(self.rows[key].category, self.market)
        for key in ("refund", "pizza"):                             # money in / EUR: untouched
            self.rows[key].refresh_from_db()
            self.assertEqual(self.rows[key].category, self.rest)

    def test_remove_the_category(self):
        # "No category" in the bar: the ticked movements go back to uncategorised.
        pick = self.rows["noodles"]
        self.client.post(reverse("review"), {"bulk_apply": "1", "pick": [pick.pk],
                                             "bulk_category": "none"})
        pick.refresh_from_db()
        self.assertIsNone(pick.category)
        self.rows["pizza"].refresh_from_db()
        self.assertEqual(self.rows["pizza"].category, self.rest)            # not ticked
        self.assertIn('value="none"', self.client.get(reverse("review")).content.decode())

    def test_unconfirm_everything_matching(self):
        # Check a bank again from the start: all its confirmed movements back to "to check".
        Transaction.objects.update(confirmed=True)
        resp = self.client.post(reverse("review") + f"?account={self.thb.pk}&status=done",
                                {"unconfirm": "1", "all_matching": "1"}, follow=True)
        self.assertContains(resp, "5 movements are to check again")
        self.assertEqual(set(Transaction.objects.filter(confirmed=True)
                             .values_list("account", flat=True)), {self.eur.pk})
        # Only the ticked ones.
        self.client.post(reverse("review"), {"unconfirm": "1", "pick": [self.rows["pizza"].pk]})
        self.assertFalse(Transaction.objects.filter(confirmed=True).exists())
        self.assertContains(self.client.get(reverse("review")), 'name="unconfirm"')

    def test_confirm_the_ticked_ones(self):
        self.client.post(reverse("review"), {"confirm_picked": "1",
                                             "pick": [self.rows["rent"].pk, self.rows["pizza"].pk]})
        self.assertEqual(set(Transaction.objects.filter(confirmed=True).values_list("pk", flat=True)),
                         {self.rows["rent"].pk, self.rows["pizza"].pk})
        self.assertIsNotNone(Transaction.objects.get(pk=self.rows["rent"].pk).confirmed_at)


class ColumnTests(TestCase):
    """The columns of Review, chosen per person (columns.py)."""

    setUp = FilterTests.setUp
    tx = FilterTests.tx

    def test_choose_columns_and_keep_them(self):
        her = User.objects.create_user("partner", password="pw-test-123456", is_staff=True)
        Transaction.objects.filter(pk=self.rows["rent"].pk).update(spent_by=her, note="December")
        Transaction.objects.filter(pk=self.rows["market"].pk).update(shared_expense=True)
        url = reverse("review")
        page = self.client.get(url)
        self.assertContains(page, '<span class="badge">Partner</span>')     # who, by default
        self.assertContains(page, "r-who\">Alex</td>")
        self.assertContains(page, "r-cbal")
        self.assertNotContains(page, "r-note")
        resp = self.client.post(reverse("table_columns"), {
            "table": "review", "query": "currency=THB", "action": "save", "col": ["who", "note"]})
        self.assertRedirects(resp, url + "?currency=THB#columns-review")
        page = self.client.get(url)                                         # kept
        self.assertContains(page, 'r-note">December</td>')
        for gone in ("r-cbal", "r-bal", "r-acct", "r-orig"):
            self.assertNotContains(page, gone)
        self.client.force_login(her)                                        # only mine
        self.assertContains(self.client.get(url), "r-cbal")
        self.client.login(username="alex", password="pw-test-123456")
        self.client.post(reverse("table_columns"), {"table": "review", "action": "reset"})
        self.assertContains(self.client.get(url), "r-cbal")

    def test_only_known_tables(self):
        self.assertEqual(self.client.post(reverse("table_columns"), {"table": "login"}).status_code, 404)
