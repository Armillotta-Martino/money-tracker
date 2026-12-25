"""Import page: for each account, the first and last movement and the
periods covered by confirmed statements, with the holes between them."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import importing
from .models import Account, ImportBatch, Transaction

User = get_user_model()


class CoverageTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        self.empty = Account.objects.create(name="Cash", currency="THB", owner=self.me)
        self.hers = Account.objects.create(name="Her bank", currency="THB", owner=self.her)
        for d in (date(2019, 2, 25), date(2020, 11, 3), date(2026, 12, 14)):
            Transaction.objects.create(account=self.fineco, date=d, amount=D("-10"),
                                       original_amount=D("-10"), original_currency="EUR",
                                       bank_description="x", created_by=self.me)
        n, self.batches = 0, []
        for start, end, status in ((date(2019, 1, 1), date(2019, 3, 31), "confirmed"),
                                   (date(2019, 4, 1), date(2019, 6, 30), "confirmed"),
                                   (date(2019, 5, 1), date(2019, 5, 31), "confirmed"),
                                   (date(2020, 10, 1), date(2020, 12, 31), "confirmed"),
                                   (date(2021, 1, 1), date(2021, 3, 31), "preview")):
            n += 1
            self.batches.append(ImportBatch.objects.create(account=self.fineco, parser="fineco_pdf", filename=f"{n}.pdf",
                                       file_sha256=str(n), status=status, period_start=start,
                                       period_end=end, created_by=self.me))
        Transaction.objects.filter(date=date(2019, 2, 25)).update(import_batch=self.batches[0])
        self.client.login(username="alex", password="pw-test-123456")

    def test_periods_are_joined_and_holes_shown(self):
        rows = {c.account.name: c for c in importing.coverage(importing.accounts_for_import(self.me))}
        self.assertNotIn("Her bank", rows)
        fineco = rows["Fineco"]
        self.assertEqual((fineco.first, fineco.last, fineco.count),
                         (date(2019, 2, 25), date(2026, 12, 14), 3))
        # Next-day and overlapping statements are one period; a preview does not count.
        self.assertEqual(fineco.statements, [(date(2019, 1, 1), date(2019, 6, 30)),
                                             (date(2020, 10, 1), date(2020, 12, 31))])
        self.assertEqual(fineco.holes, [(date(2019, 7, 1), date(2020, 9, 30))])
        self.assertEqual((fineco.files, fineco.imported), (4, 1))
        self.assertEqual((rows["Cash"].count, rows["Cash"].statements, rows["Cash"].holes), (0, [], []))

    def test_import_page_shows_it(self):
        page = self.client.get(reverse("imports"))
        self.assertContains(page, "What is in the app")
        self.assertContains(page, "Fineco")
        self.assertContains(page, "(3 movements)")
        self.assertContains(page, f'Statements (<a href="?account={self.fineco.pk}#previous">4 files</a>, 1 movement):')
        self.assertContains(page, "No movements yet.")
        self.assertNotContains(page, "Her bank")


class QuietGapTests(TestCase):
    """A gap where the balance did not change (the bank sent no statement, or
    an empty one) is "No movements", not "Missing"."""

    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.scb = Account.objects.create(name="SCB", currency="THB", owner=self.me)
        self.client.login(username="alex", password="pw-test-123456")

    def batch(self, start, end, opening, closing, lines=1):
        b = ImportBatch.objects.create(
            account=self.scb, parser="scb_pdf", filename=f"{start}.pdf", file_sha256=str(start),
            status="confirmed", period_start=start, period_end=end, created_by=self.me,
            opening_balance=None if opening is None else D(opening),
            closing_balance=None if closing is None else D(closing))
        for i in range(lines):
            b.lines.create(position=i, date=start, amount=D("1"), description="x",
                           fingerprint=f"{start}{i}", action="new")
        return b

    def row(self):
        return importing.coverage(importing.accounts_for_import(self.me))[0]

    def test_same_balance_and_nothing_in_the_app_is_quiet(self):
        self.batch(date(2025, 6, 1), date(2025, 6, 30), "129.00", "129.50")
        self.batch(date(2025, 11, 1), date(2025, 11, 30), "129.50", "0.50")
        self.batch(date(2025, 12, 1), date(2025, 12, 31), "0.50", "0.72")
        self.batch(date(2026, 1, 1), date(2026, 1, 31), None, None, lines=0)   # empty statement
        self.batch(date(2026, 5, 1), date(2026, 5, 31), "0.72", "260.72")
        self.batch(date(2026, 7, 1), date(2026, 7, 31), "300.00", "4.04")      # balance changed
        c = self.row()
        self.assertEqual(c.quiet, [(date(2025, 7, 1), date(2025, 10, 31)),
                                   (date(2026, 2, 1), date(2026, 4, 30))])
        self.assertEqual(c.holes, [(date(2026, 6, 1), date(2026, 6, 30))])
        page = self.client.get(reverse("imports"))
        self.assertContains(page, "No movements (balance unchanged)")

    def test_a_movement_in_the_gap_makes_it_missing(self):
        self.batch(date(2025, 6, 1), date(2025, 6, 30), "129.00", "129.50")
        self.batch(date(2025, 11, 1), date(2025, 11, 30), "129.50", "0.50")
        Transaction.objects.create(account=self.scb, date=date(2025, 8, 3), amount=D("-5"),
                                   original_amount=D("-5"), original_currency="THB",
                                   created_by=self.me)
        c = self.row()
        self.assertEqual((c.quiet, c.holes), ([], [(date(2025, 7, 1), date(2025, 10, 31))]))

    def test_an_empty_statement_is_confirmed_by_itself(self):
        from unittest import mock

        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        from .importers import ParsedStatement
        from .tests_flows import MEDIA
        empty = ParsedStatement(bank="SCB", currency="THB", opening_balance=None,
                                closing_balance=None, period_start=date(2026, 2, 1),
                                period_end=date(2026, 2, 28))
        with override_settings(MEDIA_ROOT=MEDIA), \
                mock.patch.dict(importing.PARSERS, {"fake": lambda f, password=None: empty}):
            batch = importing.create_preview(user=self.me, account=self.scb, parser="fake",
                                             uploaded_file=SimpleUploadedFile("e.pdf", b"%PDF e"))
        self.assertEqual(batch.status, ImportBatch.CONFIRMED)
        self.assertEqual(self.row().statements, [(date(2026, 2, 1), date(2026, 2, 28))])


class PreviousImportsTests(TestCase):
    """Previous imports: the newest 50, all of them, or every file of one
    account (the file count in "What is in the app" links there)."""

    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.me)
        self.krungsri = Account.objects.create(name="Krungsri", currency="THB", owner=self.me)
        ImportBatch.objects.create(account=self.krungsri, parser="krungsri_pdf",
                                   filename="old-krungsri.pdf", file_sha256="k",
                                   status="confirmed", period_start=date(2025, 12, 2),
                                   period_end=date(2026, 12, 1), created_by=self.me)
        for n in range(55):
            ImportBatch.objects.create(account=self.kbank, parser="kbank_pdf", filename=f"k{n}.pdf",
                                       file_sha256=str(n), status="confirmed",
                                       period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
                                       created_by=self.me)
        self.client.login(username="alex", password="pw-test-123456")

    def test_newest_fifty_then_all(self):
        page = self.client.get(reverse("imports")).content.decode()
        self.assertIn("The newest 50 of 56.", page)
        self.assertNotIn("old-krungsri.pdf", page)
        self.assertIn(f'href="?account={self.krungsri.pk}#previous">1 file</a>', page)
        page = self.client.get(reverse("imports") + "?all=1").content.decode()
        self.assertIn("old-krungsri.pdf", page)
        self.assertNotIn("The newest", page)

    def test_one_account(self):
        page = self.client.get(reverse("imports") + f"?account={self.krungsri.pk}").content.decode()
        self.assertIn("Statement files of Krungsri", page)
        self.assertIn("old-krungsri.pdf", page)
        self.assertNotIn("k1.pdf", page)
        other = User.objects.create_user("x", password="pw-test-123456")
        hidden = Account.objects.create(name="Hidden", currency="THB", owner=other)
        page = self.client.get(reverse("imports") + f"?account={hidden.pk}").content.decode()
        self.assertNotIn("Statement files of Hidden", page)              # not theirs: all instead


def short(d):
    from django.utils.formats import date_format
    return date_format(d, "SHORT_DATE_FORMAT")


class SinceOpeningTests(QuietGapTests):
    """"Complete since the account was opened": the first statement starts on
    or before the opening date (Accounts) and nothing is missing after it."""

    def test_complete_from_a_zero_opening(self):
        Account.objects.filter(pk=self.scb.pk).update(opening_date=date(2025, 9, 1),
                                                      opening_balance=D("0"))
        self.batch(date(2025, 9, 1), date(2025, 10, 24), "0.00", "50.25")
        self.batch(date(2025, 10, 25), date(2026, 2, 28), "50.25", "10.00")
        c = self.row()
        self.assertTrue(c.complete and c.from_zero)
        page = self.client.get(reverse("imports"))
        self.assertContains(page, f"Complete since the account was opened ({short(date(2025, 9, 1))}) until {short(date(2026, 2, 28))}")

    def test_before_the_first_statement_is_missing(self):
        Account.objects.filter(pk=self.scb.pk).update(opening_date=date(2025, 6, 1))
        self.batch(date(2025, 9, 1), date(2025, 9, 30), "10.00", "50.25")    # money came in before
        c = self.row()
        self.assertFalse(c.complete)
        self.assertEqual(c.holes, [(date(2025, 6, 1), date(2025, 8, 31))])
        self.assertContains(self.client.get(reverse("imports")), f"Opening date in Accounts: {short(date(2025, 6, 1))}")

    def test_opened_with_money_says_the_balance(self):
        Account.objects.filter(pk=self.scb.pk).update(opening_date=date(2025, 6, 1),
                                                      opening_balance=D("129"))
        self.batch(date(2025, 6, 1), date(2025, 6, 30), "129.00", "129.50")
        self.assertFalse(self.row().from_zero)
        self.assertContains(self.client.get(reverse("imports")),
                            f"Complete from {short(date(2025, 6, 1))} (balance then 129.00) until {short(date(2025, 6, 30))}")

    def test_before_the_first_statement_with_the_same_balance_is_quiet(self):
        Account.objects.filter(pk=self.scb.pk).update(opening_date=date(2025, 8, 1),
                                                      opening_balance=D("0"))
        self.batch(date(2025, 9, 1), date(2025, 9, 30), "0.00", "50.25")
        c = self.row()
        self.assertEqual((c.quiet, c.holes, c.complete), ([(date(2025, 8, 1), date(2025, 8, 31))], [], True))
