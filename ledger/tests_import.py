"""Tests for the statement import.

They use a fake parser, so no real bank statement is stored in the project.
"""

import glob
import os
import tempfile
from datetime import date
from decimal import Decimal
from unittest import mock, skipUnless

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from . import importing
from .importers import ParsedLine, ParsedStatement, fineco
from .models import Account, Category, FxRate, ImportLine, Rule, Transaction
from .services import add_transaction

User = get_user_model()
D = Decimal


def statement(lines, opening="100.00", closing=None, currency="EUR", ref=""):
    s = ParsedStatement(bank="Test", currency=currency, opening_balance=D(opening),
                        closing_balance=None, period_start=date(2026, 7, 1),
                        period_end=date(2026, 9, 30), account_ref=ref, lines=lines)
    s.closing_balance = D(closing) if closing is not None else s.opening_balance + s.total
    return s


def upload(name="statement.pdf", content=b"%PDF fake"):
    return SimpleUploadedFile(name, content, content_type="application/pdf")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ImportTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me,
                                             opening_balance=D("100.00"),
                                             opening_date=date(2026, 1, 1))
        self.food = Category.objects.create(name_en="Food")
        self.lines = [
            ParsedLine(date=date(2026, 7, 2), amount=D("-12.50"),
                       description="Mcd-00069it Mall Bangkok Th Carta N. ***** 111 Data Operazione 30/06/26"),
            ParsedLine(date=date(2026, 7, 3), amount=D("1.75"), description="Sconto Canone Mensile"),
            ParsedLine(date=date(2026, 7, 3), amount=D("-1.75"), description="Canone Mensile Conto"),
        ]

    def preview(self, st, name="statement.pdf", content=b"%PDF fake"):
        with mock.patch.dict(importing.PARSERS, {"fake": lambda f, password=None: st}):
            return importing.create_preview(user=self.me, account=self.fineco, parser="fake",
                                            uploaded_file=upload(name, content))

    def test_same_file_in_two_previews_is_added_once(self):
        """Bangkok Bank, Import #43 and #44: the same PDF uploaded twice,
        11 seconds apart; both previews were confirmed."""
        first = self.preview(statement(self.lines))
        second = self.preview(statement(self.lines))
        importing.confirm(first, user=self.me)
        result = importing.confirm(second, user=self.me)
        self.assertEqual((result["created"], result["skipped"]), (0, 3))
        self.assertEqual(Transaction.objects.count(), 3)
        second.refresh_from_db()
        self.assertEqual(second.status, second.CONFIRMED)

    def test_statement_that_does_not_add_up_is_rejected(self):
        with self.assertRaisesRegex(importing.ImportRejected, "does not add up"):
            self.preview(statement(self.lines, closing="999.00"))
        self.assertEqual(Transaction.objects.count(), 0)

    def test_wrong_currency_is_rejected(self):
        with self.assertRaisesRegex(importing.ImportRejected, "THB"):
            self.preview(statement(self.lines, currency="THB"))

    def test_wrong_account_is_rejected(self):
        self.fineco.bank_ref = "IT60X0542811101000000123456"
        self.fineco.save()
        with self.assertRaisesRegex(importing.ImportRejected, "IT00"):
            self.preview(statement(self.lines, ref="IT00X0000000000000000000000"))

    def test_preview_writes_nothing_until_confirmed(self):
        batch = self.preview(statement(self.lines))
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertEqual([l.action for l in batch.lines.all()], ["new"] * 3)
        result = importing.confirm(batch, user=self.me)
        self.assertEqual(result, {"created": 3, "matched": 0, "skipped": 0, "left": 0})
        # 100 - 12.50 + 1.75 - 1.75 = 87.50, exactly the closing balance.
        self.assertEqual(self.fineco.balance(date(2026, 9, 30)), D("87.50"))

    def test_continuity_with_existing_balance(self):
        batch = self.preview(statement(self.lines, opening="100.00"))
        self.assertEqual(importing.reconciliation(batch).difference, D("0"))
        batch2 = self.preview(statement(self.lines, opening="150.00"), content=b"other")
        self.assertEqual(importing.reconciliation(batch2).difference, D("-50.00"))

    def test_first_statement_can_set_opening_balance(self):
        batch = self.preview(statement(self.lines, opening="1000.00"))
        rec = importing.reconciliation(batch)
        self.assertTrue(rec.can_set_opening)
        importing.confirm(batch, user=self.me, set_opening=True)
        self.fineco.refresh_from_db()
        self.assertEqual(self.fineco.opening_balance, D("1000.00"))
        self.assertEqual(self.fineco.balance(date(2026, 9, 30)), D("987.50"))

    def test_overlapping_statement_does_not_duplicate(self):
        importing.confirm(self.preview(statement(self.lines)), user=self.me)
        more = self.lines + [ParsedLine(date=date(2026, 8, 1), amount=D("-5.00"),
                                        description="Amazon Prime")]
        batch = self.preview(statement(more), content=b"second file")
        actions = [l.action for l in batch.lines.order_by("position")]
        self.assertEqual(actions, ["duplicate", "duplicate", "duplicate", "new"])
        self.assertEqual(importing.confirm(batch, user=self.me)["created"], 1)
        self.assertEqual(Transaction.objects.count(), 4)

    def test_same_file_cannot_be_imported_twice(self):
        importing.confirm(self.preview(statement(self.lines)), user=self.me)
        with self.assertRaisesRegex(importing.ImportRejected, "already been imported"):
            self.preview(statement(self.lines))

    def test_identical_lines_same_day_are_both_kept(self):
        twice = [ParsedLine(date=date(2026, 7, 9), amount=D("-10.00"), description="Who Internet"),
                 ParsedLine(date=date(2026, 7, 9), amount=D("-10.00"), description="Who Internet")]
        importing.confirm(self.preview(statement(twice)), user=self.me)
        self.assertEqual(Transaction.objects.count(), 2)

    def test_manual_estimate_is_matched_and_replaced(self):
        FxRate.objects.create(date=date(2026, 6, 30), base="EUR", quote="THB", rate=D("38.00"))
        manual, _ = add_transaction(user=self.me, account=self.fineco, date=date(2026, 6, 30),
                                    direction="out", amount="475", currency="THB",
                                    category=self.food, description="McDonald's")
        self.assertEqual(manual.amount, D("-12.50"))
        self.assertTrue(manual.amount_is_estimated)
        # The bank charged 12.71 (card fee): within the tolerance, so it matches.
        lines = [ParsedLine(date=date(2026, 7, 2), amount=D("-12.71"),
                            description="Mcd-00069it Mall Bangkok Th Carta N. ***** 111")]
        batch = self.preview(statement(lines))
        line = batch.lines.get()
        self.assertEqual(line.action, ImportLine.MATCH)
        self.assertEqual(line.matched, manual)
        # The manual entry (30/06) moves into the statement period: no false gap.
        self.assertEqual(importing.reconciliation(batch).difference, D("0"))
        importing.confirm(batch, user=self.me)
        manual.refresh_from_db()
        self.assertEqual(manual.amount, D("-12.71"))
        self.assertEqual(manual.date, date(2026, 7, 2))           # bank booking date
        self.assertFalse(manual.amount_is_estimated)
        self.assertEqual(self.fineco.balance(date(2026, 9, 30)),
                         batch.closing_balance)
        self.assertEqual(manual.original_amount, D("-475"))      # what was paid stays
        self.assertEqual(manual.description, "McDonald's")       # your text stays
        self.assertEqual(Transaction.objects.count(), 1)

    def test_rule_and_history_suggest_categories(self):
        Rule.objects.create(pattern="canone", category=self.food)
        importing.confirm(self.preview(statement(self.lines)), user=self.me,
                          categories={})
        mcd = Transaction.objects.get(amount=D("-12.50"))
        mcd.category = self.food
        mcd.save()
        later = [ParsedLine(date=date(2026, 8, 5), amount=D("-7.00"),
                            description="Mcd-00069it Mall Bangkok Th Carta N. ***** 111 Data Operazione 03/08/26"),
                 ParsedLine(date=date(2026, 8, 5), amount=D("-1.75"),
                            description="CANONE Mensile Conto Agosto")]
        batch = self.preview(statement(later, opening="87.50"), content=b"aug")
        cats = [l.category for l in batch.lines.order_by("position")]
        self.assertEqual(cats, [self.food, self.food])

    def test_texts_that_do_not_name_the_payee_pass_nothing_on(self):
        """December 2026: every "PMT. PROMPTPAY mPhone" and "Transfer Withdrawal
        K PLUS ..." had become a restaurant, transfers to her own accounts too."""
        from . import suggest
        self.assertFalse(suggest.names_payee(suggest.text_key("PMT. PROMPTPAY mPhone")))
        self.assertFalse(suggest.names_payee(importing.merchant_key(
            "Transfer Withdrawal K PLUS To SCB X9001 SOMCHAI")))
        self.assertTrue(suggest.names_payee(suggest.text_key(
            "Transfer Withdrawal K PLUS To SCB X9001 SOMCHAI")))
        self.assertTrue(suggest.names_payee(importing.merchant_key("Remitly Cork Ie Carta N. 111")))
        for text in ("PMT. PROMPTPAY mPhone", "Transfer Withdrawal K PLUS To SCB X9001 SOMCHAI"):
            Transaction.objects.create(account=self.fineco, date=date(2026, 7, 2),
                                       amount=D("-50"), original_amount=D("-50"),
                                       original_currency="EUR", bank_description=text,
                                       category=self.food, created_by=self.me)
        suggester = importing.CategorySuggester(self.fineco, self.me)
        self.assertEqual(suggester.suggest_both("PMT. PROMPTPAY mPhone"), (None, ""))
        self.assertEqual(suggester.suggest_both(
            "Transfer Withdrawal K PLUS To BBL X9017 SOMEONE ELSE"), (None, ""))
        # The very same payee as before still gets its category.
        self.assertEqual(suggester.suggest_both(
            "Transfer Withdrawal K PLUS To SCB X9001 SOMCHAI")[0], self.food.pk)

    def test_a_merchant_with_two_categories_suggests_none(self):
        other = type(self.food).objects.create(name_en="Other", parent=self.food.parent)
        for cat, text in ((self.food, "SUPERSTORE ONE 01/07"), (other, "SUPERSTORE ONE 02/07 B")):
            Transaction.objects.create(account=self.fineco, date=date(2026, 7, 2),
                                       amount=D("-5"), original_amount=D("-5"),
                                       original_currency="EUR", bank_description=text,
                                       category=cat, created_by=self.me)
        suggester = importing.CategorySuggester(self.fineco, self.me)
        self.assertIsNone(suggester.suggest("SUPERSTORE ONE 09/07 C"))

    def test_category_learned_within_the_same_statement(self):
        manual, _ = add_transaction(user=self.me, account=self.fineco, date=date(2026, 7, 2),
                                    direction="out", amount="12.50", currency="EUR",
                                    category=self.food)
        lines = [ParsedLine(date=date(2026, 7, 2), amount=D("-12.50"),
                            description="Mcd-00069it Mall Bangkok Th Carta N. ***** 111"),
                 ParsedLine(date=date(2026, 7, 9), amount=D("-6.39"),
                            description="Mcd-00069it Mall Bangkok Th Carta N. ***** 111")]
        batch = self.preview(statement(lines))
        first, second = batch.lines.order_by("position")
        self.assertEqual(first.action, ImportLine.MATCH)
        self.assertEqual(second.category, self.food)

    def test_account_is_found_from_the_statement_number(self):
        self.fineco.bank_ref = "IT60 X054 2811 1010 0000 0123 456"
        self.fineco.save()
        st = statement(self.lines, ref="IT60X0542811101000000123456")
        with mock.patch.dict(importing.PARSERS, {"fake": lambda f, password=None: st}):
            batch = importing.create_preview(user=self.me, parser="fake", uploaded_file=upload())
        self.assertEqual(batch.account, self.fineco)

    def test_unknown_account_number_asks_for_the_account(self):
        st = statement(self.lines, ref="IT00X999")
        with mock.patch.dict(importing.PARSERS, {"fake": lambda f, password=None: st}):
            with self.assertRaisesRegex(importing.NeedsAccount, "IT00X999"):
                importing.create_preview(user=self.me, parser="fake", uploaded_file=upload())

    def test_account_number_is_remembered_after_the_first_import(self):
        importing.confirm(self.preview(statement(self.lines, ref="IT60X0542811101000000123456")),
                          user=self.me)
        self.fineco.refresh_from_db()
        self.assertEqual(self.fineco.bank_ref, "IT60X0542811101000000123456")

    def test_protected_pdf_asks_for_the_password(self):
        from pypdf import PdfWriter
        import io
        w = PdfWriter()
        w.add_blank_page(width=200, height=200)
        w.encrypt("secret-pw")
        buf = io.BytesIO()
        w.write(buf)
        for password, message in ((None, "enter its password"), ("bad", "Wrong password")):
            with self.subTest(password=password):
                with self.assertRaisesRegex(importing.NeedsPassword, message):
                    importing.create_preview(user=self.me, account=self.fineco,
                                             uploaded_file=upload(content=buf.getvalue()),
                                             password=password)

    def test_password_flow_through_the_page_keeps_the_file(self):
        from .importers import PasswordRequired
        st = statement(self.lines)

        def protected(f, password=None):
            if password != "pw-1234":
                raise PasswordRequired("This PDF is protected: enter its password.")
            return st

        self.client.login(username="alex", password="pw-test-123456")
        with mock.patch.dict(importing.PARSERS, {"fake": protected}),                 mock.patch("ledger.importing.detect_format", lambda f, pw=None: "fake"):
            first = self.client.post("/import/", {
                "file": upload(), "parser": "auto", "account": self.fineco.pk, "password": ""})
            self.assertEqual(first.status_code, 200)
            self.assertContains(first, "enter its password")
            self.assertContains(first, "statement.pdf")          # the file is kept
            # Second try: only the password, no file.
            second = self.client.post("/import/", {
                "parser": "auto", "account": self.fineco.pk, "password": "pw-1234"})
        self.assertEqual(second.status_code, 302)
        self.assertEqual(self.fineco.imports.count(), 1)

    def test_merchant_key(self):
        self.assertEqual(
            importing.merchant_key("Remitly Cork Ie Carta N. ***** 111 Data Operazione 06/03/25"),
            "remitly cork ie")
