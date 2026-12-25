"""Categories page (admin) and the rule that movements take a specific category."""

from datetime import date
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .forms import QuickAddForm, TransactionEditForm
from .models import Account, Category, Rule, Transaction

User = get_user_model()


class CategoryTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.acc = Account.objects.create(name="KBank", currency="THB", owner=self.me)
        self.food = Category.objects.create(name_en="Food", icon="🍜")
        self.bar = Category.objects.create(name_en="Bar", parent=self.food)
        self.empty = Category.objects.create(name_en="Clothing")
        self.client.login(username="alex", password="pw-test-123456")

    def tx(self, cat):
        return Transaction.objects.create(account=self.acc, date=date(2026, 11, 1), amount=D("-5"),
                                          original_amount=D("-5"), original_currency="THB",
                                          description="x", category=cat, created_by=self.me)

    def test_movements_take_only_specific_categories(self):
        form = QuickAddForm(user=self.me)
        self.assertEqual(list(form.fields["category"].queryset), [self.bar])
        tx = self.tx(self.bar)
        edit = TransactionEditForm(instance=tx, user=self.me) \
            if "user" in TransactionEditForm.__init__.__code__.co_varnames else TransactionEditForm(instance=tx)
        self.assertNotIn(self.food, list(edit.fields["category"].queryset))

    def test_picker_hides_general_categories_without_specific_ones(self):
        resp = self.client.get(reverse("add"))
        ids = {c["id"] for c in resp.context["picker_categories"]}
        self.assertEqual(ids, {self.food.pk, self.bar.pk})

    def test_page_is_admin_only(self):
        self.assertContains(self.client.get(reverse("categories")), "Bar")
        self.client.logout()
        self.client.login(username="partner", password="pw-test-123456")
        self.assertNotEqual(self.client.get(reverse("categories")).status_code, 200)
        self.assertNotEqual(self.client.post(reverse("category_new"), {"name_en": "X"}).status_code, 302)
        self.assertFalse(Category.objects.filter(name_en="X").exists())

    def post(self, url, **data):
        base = {"parent": "", "name_en": "", "name_it": "", "name_th": "", "icon": "",
                "counts_as_spending": "on"}
        return self.client.post(url, {**base, **data})

    def test_add_specific_and_general(self):
        resp = self.post(reverse("category_new"), parent=self.food.pk, name_en="Street food",
                         name_it="Cibo di strada")
        self.assertRedirects(resp, reverse("categories"))
        street = Category.objects.get(name_en="Street food")
        self.assertEqual((street.parent, street.name_it), (self.food, "Cibo di strada"))
        self.post(reverse("category_new"), name_en="Pets")
        self.assertIsNone(Category.objects.get(name_en="Pets").parent)
        # Same name under the same general category: refused.
        resp = self.post(reverse("category_new"), parent=self.food.pk, name_en="bar")
        self.assertEqual(resp.status_code, 400)

    def test_a_general_with_specific_ones_cannot_become_specific(self):
        resp = self.post(reverse("category_edit", args=[self.food.pk]), parent=self.empty.pk,
                         name_en="Food")
        self.assertEqual(resp.status_code, 400)
        self.food.refresh_from_db()
        self.assertIsNone(self.food.parent)

    def test_rename_and_move(self):
        self.post(reverse("category_edit", args=[self.bar.pk]), parent=self.empty.pk,
                  name_en="Pub", icon="🍺")
        self.bar.refresh_from_db()
        self.assertEqual((self.bar.name_en, self.bar.parent, self.bar.icon), ("Pub", self.empty, "🍺"))

    def test_delete_moves_movements_and_rules(self):
        cafe = Category.objects.create(name_en="Cafe", parent=self.food)
        tx = self.tx(self.bar)
        rule = Rule.objects.create(pattern="STARBUCKS", category=self.bar)
        url = reverse("category_edit", args=[self.bar.pk])
        # Movements but no destination: refused.
        self.client.post(url, {"action": "delete"})
        self.assertTrue(Category.objects.filter(pk=self.bar.pk).exists())
        self.client.post(url, {"action": "delete", "move_to": cafe.pk})
        self.assertFalse(Category.objects.filter(pk=self.bar.pk).exists())
        tx.refresh_from_db()
        rule.refresh_from_db()
        self.assertEqual((tx.category, rule.category), (cafe, cafe))

    def test_general_with_specific_ones_is_not_deleted(self):
        self.client.post(reverse("category_edit", args=[self.food.pk]), {"action": "delete"})
        self.assertTrue(Category.objects.filter(pk=self.food.pk).exists())
        self.client.post(reverse("category_edit", args=[self.empty.pk]), {"action": "delete"})
        self.assertFalse(Category.objects.filter(pk=self.empty.pk).exists())

    @mock.patch.dict("os.environ", {"AI_PROVIDER": "groq", "AI_API_KEY": "test-key-not-real"})
    def test_empty_names_are_translated_by_the_ai(self):
        def fake(texts, code):
            return [f"[{code}] {t}" for t in texts]
        with mock.patch("ledger.ai.translate_app_texts", side_effect=fake):
            self.post(reverse("category_new"), parent=self.food.pk, name_en="Noodles",
                      name_it="Spaghetti")
        cat = Category.objects.get(name_en="Noodles")
        self.assertEqual((cat.name_it, cat.name_th), ("Spaghetti", "[th] Noodles"))


    def test_a_specific_with_movements_cannot_become_general(self):
        self.tx(self.bar)
        resp = self.post(reverse("category_edit", args=[self.bar.pk]), name_en="Bar")
        self.assertEqual(resp.status_code, 400)
        self.bar.refresh_from_db()
        self.assertEqual(self.bar.parent, self.food)


class SafeNextTests(TestCase):
    def test_edit_page_never_redirects_to_another_site(self):
        me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        acc = Account.objects.create(name="KBank", currency="THB", owner=me)
        tx = Transaction.objects.create(account=acc, date=date(2026, 11, 1), amount=D("-5"),
                                        original_amount=D("-5"), original_currency="THB",
                                        description="x", created_by=me)
        self.client.login(username="alex", password="pw-test-123456")
        for bad in ("/\evil.example", "//evil.example", "https://evil.example/"):
            resp = self.client.post(reverse("transaction_edit", args=[tx.pk]),
                                    {"delete": "1", "next": bad})
            self.assertEqual(resp["Location"], reverse("transactions"), bad)
            tx.save()      # recreate for the next try
