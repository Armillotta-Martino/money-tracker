"""The time of day: read from Thai statements, kept on import, added to
movements imported before, typed on the edit page, shown on Review."""

from datetime import date, datetime, time
from decimal import Decimal as D
from io import StringIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from . import importing
from .importers import ParsedLine, thai_pdf, thai_xlsx
from .importers.base import parse_time
from .models import ImportBatch, Transaction
from .tests_flows import MEDIA
from .tests_import import statement
from .tests_pages import Base, tx
from .tests_parsers import KBankTests


class ParseTimeTests(SimpleTestCase):
    def test_forms(self):
        self.assertEqual(parse_time("16:16"), time(16, 16))
        self.assertEqual(parse_time("19:02:26"), time(19, 2, 26))
        self.assertEqual(parse_time(time(8, 5)), time(8, 5))
        self.assertEqual(parse_time(datetime(2026, 1, 1, 7, 30)), time(7, 30))
        for nothing in ("00:00:00", "05-10-25", "", None, "25:00", "Branch"):
            self.assertIsNone(parse_time(nothing), nothing)

    def test_kbank_excel(self):
        st = thai_xlsx.parse_kbank_xlsx(KBankTests().build())
        self.assertEqual([l.time for l in st.lines], [time(23, 20), time(19, 40)])

    def test_line_patterns_keep_the_time(self):
        self.assertEqual(thai_pdf.KBANK_LINE.match("05-10-25 19:40 Payment 615.00").group(2), "19:40")
        m = thai_pdf.KRUNGSRI_LINE.match("19/02/2026 16:16:26 Transfer Promp... 101.00 1,500.00 X")
        self.assertEqual((m.group(2), m.group(3)[:8]), ("16:16:26", "Transfer"))
        m = thai_pdf.SCB_LINE.match("01/08/26 22:36 X2 ENET 219.00 9,781.00Top-Up WIDx0123/K Plus W")
        self.assertEqual((m.group(2), m.group(4), m.group(5), m.group(6)),
                         ("22:36", "ENET", "219.00", "9,781.00"))


@override_settings(MEDIA_ROOT=MEDIA)
class ImportTimeTests(Base):
    LINES = [ParsedLine(date=date(2026, 7, 2), amount=D("-12.50"), description="Shop",
                        time=time(9, 15)),
             ParsedLine(date=date(2026, 7, 3), amount=D("-3.00"), description="Coffee")]

    def preview(self, lines, content=b"%PDF a"):
        with mock.patch.dict(importing.PARSERS, {"fake": lambda f, password=None: statement(lines)}):
            return importing.create_preview(user=self.me, account=self.fineco, parser="fake",
                                            uploaded_file=SimpleUploadedFile("s.pdf", content))

    def test_import_keeps_the_time(self):
        importing.confirm(self.preview(self.LINES), user=self.me)
        got = dict(Transaction.objects.values_list("bank_description", "time"))
        self.assertEqual(got, {"Shop": time(9, 15), "Coffee": None})

    def test_uploading_again_adds_the_missing_times(self):
        old = [ParsedLine(date=l.date, amount=l.amount, description=l.description) for l in self.LINES]
        importing.confirm(self.preview(old), user=self.me)
        self.assertFalse(Transaction.objects.exclude(time=None).exists())
        with self.assertRaisesRegex(importing.ImportRejected, "added to 1 of its movements"):
            self.preview(self.LINES)                       # same file: refused, times added
        self.assertEqual(Transaction.objects.get(bank_description="Shop").time, time(9, 15))
        Transaction.objects.filter(bank_description="Shop").update(time=time(10, 0))
        with self.assertRaisesRegex(importing.ImportRejected, r"imported into this account\.$"):
            self.preview(self.LINES)                       # a time already there is kept
        self.assertEqual(Transaction.objects.get(bank_description="Shop").time, time(10, 0))

    def test_command_reads_the_stored_files(self):
        old = [ParsedLine(date=l.date, amount=l.amount, description=l.description) for l in self.LINES]
        batch = self.preview(old)
        importing.confirm(batch, user=self.me)
        ImportBatch.objects.filter(pk=batch.pk).update(parser="kbank_pdf")
        out = StringIO()
        with mock.patch.dict(importing.PARSERS, {"kbank_pdf": lambda f, password=None: statement(self.LINES)}):
            call_command("fill_times", "--dry-run", stdout=out)
            self.assertIn("1 movements would get their time", out.getvalue())
            self.assertFalse(Transaction.objects.exclude(time=None).exists())
            call_command("fill_times", stdout=StringIO())
        self.assertEqual(Transaction.objects.get(bank_description="Shop").time, time(9, 15))


    def test_import_page_adds_the_times_with_the_password(self):
        from .importers import PasswordRequired
        old = [ParsedLine(date=l.date, amount=l.amount, description=l.description) for l in self.LINES]
        batch = self.preview(old)
        importing.confirm(batch, user=self.me)
        ImportBatch.objects.filter(pk=batch.pk).update(parser="kbank_pdf")
        self.login()
        url = reverse("import_detail", args=[batch.pk])

        def locked(f, password=None):
            if password != "pw-test":
                raise PasswordRequired("locked")
            return statement(self.LINES)

        page = self.client.get(url)
        self.assertContains(page, 'name="add_times"')
        self.assertContains(page, "2 movements of this statement have no time yet")
        with mock.patch.dict(importing.PARSERS, {"kbank_pdf": locked}):
            resp = self.client.post(url, {"add_times": "1"}, follow=True)
            self.assertContains(resp, "This file is locked")
            resp = self.client.post(url, {"add_times": "1", "password": "pw-test"}, follow=True)
        self.assertContains(resp, "The time of day was added to 1 movement.")
        self.assertEqual(Transaction.objects.get(bank_description="Shop").time, time(9, 15))
        # Coffee has no time in the file: still offered, nothing more to add.
        self.assertContains(resp, "1 movement of this statement has no time yet")

    def test_not_offered_for_statements_without_times(self):
        batch = self.preview(self.LINES)
        importing.confirm(batch, user=self.me)                  # parser "fake": no times printed
        self.login()
        self.assertNotContains(self.client.get(reverse("import_detail", args=[batch.pk])),
                               'name="add_times"')


class EditAndReviewTests(Base):
    def setUp(self):
        super().setUp()
        self.login()
        self.t = tx(self.fineco, date(2026, 7, 2), "-12.50", "Lunch")

    def save(self, when):
        return self.client.post(reverse("transaction_edit", args=[self.t.pk]), {
            "direction": "out", "amount_abs": "12.50", "date": "2026-07-02", "time": when,
            "account": self.fineco.pk, "description": "Lunch", "category": "",
            "original_currency": "EUR", "note": "", "who": "", "tags_text": ""})

    def test_typed_on_the_edit_page_and_shown_on_review(self):
        self.assertContains(self.client.get(reverse("transaction_edit", args=[self.t.pk])),
                            'type="time"')
        self.assertEqual(self.save("13:05").status_code, 302)
        self.t.refresh_from_db()
        self.assertEqual(self.t.time, time(13, 5))
        self.assertContains(self.client.get(reverse("review")), '<span class="r-time">13:05</span>')
        self.save("")                                        # optional: can be removed
        self.t.refresh_from_db()
        self.assertIsNone(self.t.time)
        self.assertNotContains(self.client.get(reverse("review")), 'class="r-time"')

    def test_not_on_the_movements_list(self):
        self.save("13:05")
        self.assertNotContains(self.client.get(reverse("transactions")), "13:05")


@override_settings(MEDIA_ROOT=MEDIA)
class ImportFilterTests(ImportTimeTests):
    """Import page: after the import, New and Matched still list their rows."""

    def test_imported_rows_keep_their_kind(self):
        batch = self.preview(self.LINES)
        importing.confirm(batch, user=self.me)
        self.login()
        page = self.client.get(reverse("import_detail", args=[batch.pk])).content.decode()
        self.assertEqual(page.count('data-action="new" data-done="1"'), 2)
        self.assertIn('data-show="done"', page)
