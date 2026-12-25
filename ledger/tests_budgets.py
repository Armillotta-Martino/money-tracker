"""Budgets: a monthly limit per category, with a bar on the Overview."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import budgets
from .models import Account, Budget, Category, Transaction

User = get_user_model()


class BudgetTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.her,
                                            visibility=Account.PERSONAL)
        self.joint = Account.objects.create(name="Joint", currency="THB", owner=self.me,
                                            visibility=Account.SHARED)
        food = Category.objects.create(name_en="Food", icon="🍜")
        self.food = food
        self.restaurants = Category.objects.create(name_en="Restaurants", parent=food)
        self.market = Category.objects.create(name_en="Market", parent=food)
        banks = Category.objects.create(name_en="Banks", is_internal_transfer=True)
        self.between = Category.objects.create(name_en="Between own accounts", parent=banks)

    def tx(self, account, d, amount, category, **kw):
        return Transaction.objects.create(account=account, date=d, amount=D(amount),
                                          original_amount=D(amount), original_currency="THB",
                                          category=category, created_by=account.owner, **kw)

    def budget(self, category, amount, **kw):
        kw.setdefault("start", date(2026, 12, 1))
        return Budget.objects.create(category=category, amount=D(amount), currency="THB",
                                     created_by=self.me, **kw)

    def test_a_general_budget_counts_its_specific_categories(self):
        b = self.budget(self.food, "10000")
        self.tx(self.kbank, date(2026, 12, 2), "-1500", self.restaurants)
        self.tx(self.joint, date(2026, 12, 3), "-2500", self.market)
        self.tx(self.joint, date(2026, 12, 4), "200", self.market)          # a refund
        self.tx(self.joint, date(2026, 11, 30), "-9000", self.market)      # last month
        self.tx(self.joint, date(2026, 12, 4), "-5000", self.between)      # not spending
        s = budgets.status(b, self.me, date(2026, 12, 15))
        self.assertEqual((s.spent, s.limit, s.left), (D("3800"), D("10000"), D("6200")))
        self.assertEqual(s.level, budgets.OK)
        only = budgets.status(self.budget(self.restaurants, "1000"), self.me, date(2026, 12, 15))
        self.assertEqual((only.spent, only.level), (D("1500"), budgets.OVER))

    def test_amber_when_ahead_of_the_month(self):
        b = self.budget(self.food, "3000")
        self.tx(self.joint, date(2026, 12, 2), "-1000", self.market)
        self.assertEqual(budgets.status(b, self.me, date(2026, 12, 5)).level, budgets.AHEAD)
        self.assertEqual(budgets.status(b, self.me, date(2026, 12, 20)).level, budgets.OK)

    def test_a_persons_budget_and_shared_spending(self):
        b = self.budget(self.food, "5000", person=self.her)
        self.tx(self.kbank, date(2026, 12, 2), "-1000", self.market)                  # hers
        self.tx(self.joint, date(2026, 12, 2), "-600", self.market, shared_expense=True)
        self.tx(self.joint, date(2026, 12, 3), "-400", self.market, spent_by=self.her)
        self.tx(self.joint, date(2026, 12, 3), "-700", self.market)                   # mine
        self.tx(self.kbank, date(2026, 12, 3), "-900", self.market, spent_by=self.me)  # mine
        self.assertEqual(budgets.status(b, self.me, date(2026, 12, 20)).spent, D("1700"))

    def test_carry_over(self):
        b = self.budget(self.food, "1000", carry_over=True, start=date(2026, 10, 1))
        self.tx(self.joint, date(2026, 10, 5), "-600", self.market)    # 400 left
        self.tx(self.joint, date(2026, 11, 5), "-1300", self.market)   # 300 over
        s = budgets.status(b, self.me, date(2026, 12, 20))
        self.assertEqual((s.carried, s.limit), (D("100"), D("1100")))
        b.carry_over = False
        self.assertEqual(budgets.status(b, self.me, date(2026, 12, 20)).limit, D("1000"))

    def test_pages_and_who_sees_what(self):
        self.client.login(username="partner", password="pw-test-123456")
        resp = self.client.post(reverse("budget_new"), {
            "category": self.food.pk, "amount": "8000", "currency": "THB", "person": self.her.pk,
            "start": "2026-12"})
        self.assertRedirects(resp, reverse("budgets"), fetch_redirect_response=False)
        hers = Budget.objects.get()
        self.assertEqual((hers.person, hers.start), (self.her, date(2026, 12, 1)))
        # She cannot make one for somebody else.
        resp = self.client.post(reverse("budget_new"), {
            "category": self.food.pk, "amount": "8000", "currency": "THB", "person": self.me.pk,
            "start": "2026-12"})
        self.assertEqual(resp.status_code, 200)
        mine = self.budget(self.restaurants, "2000", person=self.me)
        self.assertEqual(self.client.get(reverse("budget_edit", args=[mine.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("budgets")), "Restaurants")
        self.client.login(username="alex", password="pw-test-123456")
        page = self.client.get(reverse("budgets"))
        self.assertContains(page, "Restaurants")
        self.assertContains(page, reverse("budget_edit", args=[hers.pk]))
        self.client.post(reverse("budget_edit", args=[mine.pk]), {"delete": "1"})
        self.assertFalse(Budget.objects.filter(pk=mine.pk).exists())

    def test_the_overview_shows_the_bars(self):
        self.budget(self.food, "8000", start=date(2020, 1, 1))
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("home"))
        self.assertContains(resp, "Budgets this month")
        self.assertContains(resp, "budget-bar")

    def test_transfer_categories_cannot_have_a_budget(self):
        from .forms import BudgetForm
        form = BudgetForm(user=self.me)
        self.assertNotIn(self.between, list(form.fields["category"].queryset))
        self.assertIn(self.food, list(form.fields["category"].queryset))
