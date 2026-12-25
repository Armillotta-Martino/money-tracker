"""Sheets history import, the Reports page and the check against the Recaps."""

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import history, reports
from .importers.sheets import SheetRow
from .management.commands.seed_categories import seed
from .models import Account, Category, FxRate, Transaction

User = get_user_model()


def row(day, amount, account="Fineco", primary="Food", secondary="Restaurants",
        name="Restaurant", detail="", currency="EUR", month=3, bank="SHOP"):
    amount = Decimal(amount)
    return SheetRow(year=2024, month=month, row=3, name=name, detail=detail,
                    bank_description=bank, date=date(2024, month, day), value_date=None,
                    account=account, amount=amount, currency=currency, eur=amount,
                    primary=primary, secondary=secondary, counted=True)


class HistoryImportTests(TestCase):
    def setUp(self):
        seed()
        self.me = User.objects.create_user("alex", password="pw-test-123456")

    def test_creates_accounts_categories_and_transactions(self):
        result = history.import_rows([
            row(2, "-20", detail="Pizza"),
            row(3, "1200", primary="Work", secondary="Salary", name="Salary"),
            row(4, "-500", account="Bangkok bank", currency="THB",
                primary="House", secondary="Rent", name="Rent"),
        ], self.me)
        self.assertEqual(result.created, 3)
        fineco = Account.objects.get(name="Fineco")
        bbl = Account.objects.get(name="Bangkok Bank")
        self.assertEqual((fineco.currency, bbl.currency), ("EUR", "THB"))
        self.assertEqual(fineco.owner, self.me)
        self.assertEqual(fineco.balance(), Decimal("1180.00"))
        pizza = Transaction.objects.get(amount=Decimal("-20"))
        self.assertEqual(pizza.description, "Restaurant – Pizza")
        self.assertEqual(str(pizza.category.parent.name_en), "Food")

    def test_running_twice_adds_nothing(self):
        rows = [row(2, "-20"), row(2, "-20"), row(5, "-7")]
        history.import_rows(rows, self.me)
        again = history.import_rows(rows, self.me)
        self.assertEqual((again.created, again.skipped), (0, 3))
        self.assertEqual(Transaction.objects.count(), 3)

    def test_joins_a_movement_already_imported_from_a_statement(self):
        fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me,
                                        opening_balance=Decimal("500"),
                                        opening_date=date(2024, 10, 1))
        tx = Transaction.objects.create(account=fineco, date=date(2024, 3, 4),
                                        amount=Decimal("-20"), original_amount=Decimal("-20"),
                                        original_currency="EUR", bank_description="SHOP",
                                        fingerprint="statement-line", created_by=self.me)
        result = history.import_rows([row(2, "-20", detail="Pizza")], self.me)
        self.assertEqual((result.created, result.joined), (0, 1))
        tx.refresh_from_db()
        self.assertEqual(tx.category.name_en, "Restaurants")
        self.assertTrue(tx.source.startswith("sheets:"))
        # The Sheets balances start from zero: the opening moves to the first row.
        fineco.refresh_from_db()
        self.assertEqual((fineco.opening_balance, fineco.opening_date),
                         (Decimal("0"), date(2024, 3, 2)))

    def test_history_rows_are_matched_by_a_later_statement(self):
        # A statement imported later must not create the same movement again.
        from .importing import _find_manual_match
        from .importers.base import ParsedLine

        history.import_rows([row(2, "-20")], self.me)
        fineco = Account.objects.get(name="Fineco")
        line = ParsedLine(date=date(2024, 3, 3), amount=Decimal("-20"), description="SHOP")
        self.assertIsNotNone(_find_manual_match(fineco, line, set()))

    def test_movement_and_trading_are_not_spending(self):
        history.import_rows([
            row(2, "-20"),
            row(3, "-1000", primary="Banks", secondary="Movement", name="Movement"),
            row(4, "-3", primary="Trading", secondary="Charges", name="Charges"),
            row(5, "-2", primary="Banks", secondary="Fees", name="Bank fees"),
        ], self.me)
        rep = reports.year_by_category(self.me, 2024, "EUR")
        self.assertEqual(rep.expenses[2], Decimal("22"))
        self.assertEqual(rep.excluded[2], Decimal("-1003"))
        self.assertEqual(rep.line_for("Banks").months[2], Decimal("-2"))
        self.assertIsNone(rep.line_for("Trading"))


class ReportViewTests(TestCase):
    def setUp(self):
        seed()
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        history.import_rows([row(2, "-20"), row(3, "1200", primary="Work",
                                                 secondary="Salary", name="Salary")], self.me)
        secret = Account.objects.create(name="Secret", currency="EUR", owner=self.me,
                                        visibility=Account.HIDDEN)
        food = Category.objects.get(parent=None, name_en="Food")
        Transaction.objects.create(account=secret, date=date(2024, 3, 9), amount=Decimal("-777"),
                                   original_amount=Decimal("-777"), original_currency="EUR",
                                   category=food, created_by=self.me)

    def test_report_page(self):
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("reports"), {"year": 2024, "month": 3})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "797.00")          # 20 + 777 spent on food in March
        self.assertContains(resp, "1,200.00")

    def test_partner_report_never_counts_the_hidden_account(self):
        self.client.login(username="partner", password="pw-test-123456")
        resp = self.client.get(reverse("reports"), {"year": 2024, "month": 3, "scope": "all"})
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "777")
        self.assertNotContains(resp, "Secret")

    def test_bad_parameters_fall_back(self):
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("reports"), {"year": "x", "month": "99",
                                                    "currency": "<script>"})
        self.assertEqual(resp.status_code, 200)

    def test_transactions_month_filter(self):
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("transactions"), {"month": "2024-03"})
        self.assertEqual(resp.context["page"].paginator.count, 3)
        resp = self.client.get(reverse("transactions"), {"month": "2024-04"})
        self.assertEqual(resp.context["page"].paginator.count, 0)
