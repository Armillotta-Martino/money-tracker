"""Actions that change data and error paths that no other test opened:
cancelling an import, statements that need a password or an account,
deleting assets and instruments, linking / unlinking / dismissing
transfers, search on the lists, recognising Excel formats, the self-check
warnings, and the edge cases of bank documents and their review."""

import io
import os
import json
import tempfile
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import doc_check, health, importing, logs
from .importers import ParsedLine, ParseError, detect_format, trade_republic
from .models import (Account, Asset, BankDocument, ImportBatch, Instrument, Trade, Transaction,
                     TransferDismissal)
from .tests_import import statement
from .tests_pages import Base, tx

MEDIA = tempfile.mkdtemp()


def xlsx(rows):
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@override_settings(MEDIA_ROOT=MEDIA)
class ImportFlowTests(Base):
    LINES = [ParsedLine(date=date(2026, 7, 2), amount=D("-12.50"), description="Shop")]

    def fake(self, parse):
        """The import form only offers the known formats: add the fake one."""
        from . import importers
        return mock.patch.multiple(importers, PARSER_CHOICES=importers.PARSER_CHOICES + [("fake", "Fake")]),             mock.patch.dict(importing.PARSERS, {"fake": parse})

    def post(self, parse, file=True, **data):
        a, b = self.fake(parse)
        with a, b:
            if file:
                data["file"] = SimpleUploadedFile("s.pdf", b"%PDF fake")
            return self.client.post(reverse("imports"), {"parser": "fake", **data})

    def setUp(self):
        super().setUp()
        self.login()

    def test_cancel_a_preview_deletes_it_and_its_file(self):
        self.post(lambda f, password=None: statement(self.LINES), account=self.fineco.pk)
        batch = ImportBatch.objects.get()
        path = Path(batch.file.path)
        self.assertTrue(path.exists())
        resp = self.client.post(reverse("import_detail", args=[batch.pk]), {"cancel": "1"})
        self.assertRedirects(resp, reverse("imports"), fetch_redirect_response=False)
        self.assertFalse(ImportBatch.objects.exists())
        self.assertFalse(path.exists())
        self.assertFalse(Transaction.objects.exists())

    def test_password_is_asked_and_the_file_kept(self):
        from .importers import PasswordRequired

        def parse(f, password=None):
            if password != "secret":
                raise PasswordRequired("This PDF is protected by a password.")
            return statement(self.LINES)
        resp = self.post(parse, account=self.fineco.pk)
        self.assertContains(resp, "protected by a password")
        self.assertTrue(resp.context["kept"])
        resp = self.post(parse, file=False, password="secret",          # no new file: the kept one
                         account=self.fineco.pk)
        self.assertRedirects(resp, reverse("import_detail", args=[ImportBatch.objects.get().pk]),
                             fetch_redirect_response=False)

    def test_account_is_asked_when_the_statement_does_not_say(self):
        resp = self.post(lambda f, password=None: statement(self.LINES))
        self.assertContains(resp, "Choose the account")
        self.assertFalse(ImportBatch.objects.exists())

    def test_rejected_statement_and_start_over(self):
        resp = self.post(lambda f, password=None: statement(self.LINES, closing="1.00"),
                         account=self.fineco.pk)
        self.assertContains(resp, "does not add up")
        resp = self.client.post(reverse("imports"), {"start_over": "1"})
        self.assertRedirects(resp, reverse("imports"), fetch_redirect_response=False)

    def test_confirm_shows_the_app_balance_at_the_end(self):
        self.post(lambda f, password=None: statement(self.LINES), account=self.fineco.pk)
        batch = ImportBatch.objects.get()
        self.client.post(reverse("import_detail", args=[batch.pk]), {})
        self.assertEqual(Transaction.objects.get().amount, D("-12.50"))
        resp = self.client.get(reverse("import_detail", args=[batch.pk]))
        self.assertIn("app_closing", resp.context)


class DeleteTests(Base):
    def test_asset_delete_only_by_its_owner(self):
        asset = Asset.objects.create(name="Bike", owner=self.me, purchase_date=date(2025, 1, 1),
                                     price=D("500"), first_year_rate=10, yearly_rate=10)
        self.login("partner")
        self.assertEqual(self.client.post(reverse("asset_edit", args=[asset.pk]),
                                          {"delete": "1"}).status_code, 404)
        self.login()
        self.assertRedirects(self.client.post(reverse("asset_edit", args=[asset.pk]), {"delete": "1"}),
                             reverse("assets"), fetch_redirect_response=False)
        self.assertFalse(Asset.objects.exists())

    def test_instrument_with_trades_is_kept(self):
        used = Instrument.objects.create(name="SP500", currency="USD", kind=Instrument.CFD)
        free = Instrument.objects.create(name="Old", currency="USD", kind=Instrument.CFD)
        Trade.objects.create(account=self.fineco, instrument=used, date=date(2026, 1, 5), side="buy",
                             quantity=D("1"), price=D("6000"), fx_rate=D("1.10"),
                             counter_value_eur=D("5454.55"), margin_pct=D("5"))
        self.login()
        self.client.post(reverse("instrument_edit", args=[used.pk]), {"delete": "1"})
        self.client.post(reverse("instrument_edit", args=[free.pk]), {"delete": "1"})
        self.assertEqual(list(Instrument.objects.values_list("name", flat=True)), ["SP500"])

    def test_deleting_one_leg_of_a_transfer_frees_the_other(self):
        from . import transfers
        other = type(self.fineco).objects.create(name="Hype", currency="EUR", owner=self.me)
        out = tx(self.fineco, date(2026, 3, 1), "-100", "To Hype")
        inn = tx(other, date(2026, 3, 1), "100", "From Fineco")
        transfers.link(self.me, out, inn)
        self.login()
        self.client.post(reverse("transaction_edit", args=[out.pk]), {"delete": "1"})
        inn.refresh_from_db()
        self.assertIsNone(inn.transfer_peer_id)
        self.assertIsNone(inn.category_id)                     # transfer category removed


class TransferActionTests(Base):
    def setUp(self):
        super().setUp()
        self.hype = type(self.fineco).objects.create(name="Hype", currency="EUR", owner=self.me)
        self.out = tx(self.fineco, date(2026, 3, 1), "-100", "To Hype")
        self.inn = tx(self.hype, date(2026, 3, 2), "100", "From Fineco")
        self.login()

    def act(self, action, **extra):
        return self.client.post(reverse("transfers"), {"action": action, "out": self.out.pk,
                                                       "in": self.inn.pk, **extra})

    def test_link_unlink_dismiss(self):
        self.act("link")
        self.out.refresh_from_db()
        self.assertEqual(self.out.transfer_peer_id, self.inn.pk)
        self.assertEqual(self.act("link").status_code, 302)    # already linked: a message, no crash
        self.client.post(reverse("transfers"), {"action": "unlink", "tx": self.out.pk})
        self.out.refresh_from_db()
        self.assertIsNone(self.out.transfer_peer_id)
        self.act("dismiss")
        self.assertTrue(TransferDismissal.objects.filter(out_tx=self.out, in_tx=self.inn).exists())

    def test_next_must_stay_on_the_site(self):
        resp = self.act("dismiss", next="https://evil.example/")
        self.assertEqual(resp["Location"], reverse("review") + "#transfers")


class SearchTests(Base):
    def test_transactions_and_review_search_description_bank_text_and_note(self):
        tx(self.fineco, date(2026, 3, 1), "-5", "Coffee")
        tx(self.fineco, date(2026, 3, 2), "-7", "", bank_description="GRAB BANGKOK")
        tx(self.fineco, date(2026, 3, 3), "-9", "Lunch", note="with Anna")
        self.login()
        for name in ("transactions", "review"):
            for q, want in (("coffee", "Coffee"), ("grab", ""), ("anna", "Lunch")):
                with self.subTest(page=name, q=q):
                    page = self.client.get(reverse(name), {"q": q}).context["page"]
                    self.assertEqual([t.description for t in page], [want])


class DetectFormatTests(SimpleTestCase):
    def test_excel_formats(self):
        cases = [
            ([["Data operazione", "Data contabile", "Importo"]], "hype_xlsx"),
            ([["Date", "Particulars", "Withdrawal"]], "bbl_xlsx"),
            ([["Descriptions", "Outstanding Balance"]], "kbank_xlsx"),
        ]
        for rows, want in cases:
            with self.subTest(want=want):
                self.assertEqual(detect_format(xlsx(rows)), want)
        with self.assertRaises(ParseError):
            detect_format(xlsx([["Something", "else"]]))

    def test_text_and_unknown_files(self):
        with self.assertRaisesRegex(ParseError, "CSV"):
            detect_format(io.BytesIO(b"a,b,c\n1,2,3\n"))
        with self.assertRaises(ParseError):
            detect_format(io.BytesIO(b"PK\x03\x04 not really a zip"))

    def test_trade_republic_edge_cases(self):
        head = ('"datetime","date","account_type","category","type","asset_class","name","symbol",'
                '"shares","price","amount","fee","tax","currency","original_amount",'
                '"original_currency","fx_rate","description","transaction_id"\n')
        zero = '"x","2026-08-01","D","CASH","X","","","","","","0","","","EUR","","","","Nothing","1"\n'
        usd = '"x","2026-08-02","D","CASH","X","","","","","","5","","","USD","","","","Coin","2"\n'
        eur = '"x","2026-08-03","D","CASH","X","","","","","","7","","","EUR","","","","Pay","3"\n'
        st = trade_republic.parse_csv(io.BytesIO((head + zero + eur).encode()))
        self.assertEqual([l.description for l in st.lines], ["Pay"])         # zero skipped
        with self.assertRaisesRegex(ParseError, "mixes currencies"):
            trade_republic.parse_csv(io.BytesIO((head + usd + eur).encode()))
        with self.assertRaisesRegex(ParseError, "Unreadable amount"):
            trade_republic.parse_csv(io.BytesIO((head + eur.replace('"7"', '"seven"')).encode()))
        with self.assertRaises(ParseError):
            trade_republic.parse_csv(io.BytesIO(b"a,b\n1,2\n"))


class HealthCheckTests(Base):
    def test_prices_reference_and_translations_warnings(self):
        from .models import FxRate, Price
        today = timezone.localdate()
        self.assertEqual(health.check_exchange_rates(today)[:2], (health.WARNING, "fx_missing"))
        FxRate.objects.create(date=today - timedelta(days=9), base="EUR", quote="THB", rate=D("38"))
        self.assertEqual(health.check_exchange_rates(today)[0], health.WARNING)
        self.assertEqual(health.check_prices(today)[1], "prices_none")
        inst = Instrument.objects.create(name="SP500", currency="USD", kind=Instrument.CFD,
                                         price_symbol="^GSPC")
        Trade.objects.create(account=self.fineco, instrument=inst, date=date(2026, 1, 5), side="buy",
                             quantity=D("1"), price=D("6000"), fx_rate=D("1.10"),
                             counter_value_eur=D("5454.55"), margin_pct=D("5"))
        status, code, _v = health.check_prices(today)
        self.assertIn(code, ("prices_missing", "prices_age"))
        Price.objects.create(instrument=inst, date=today, close=D("6100"))
        self.assertEqual(health.check_prices(today)[0], health.OK)
        Price.objects.filter(instrument=inst).update(date=today - timedelta(days=10))
        self.assertEqual(health.check_prices(today), (health.WARNING, "prices_age", {"days": 10}))

    def test_a_crashing_page_is_reported(self):
        self.assertEqual(health.check_pages()[:2], (health.OK, "pages"))
        with mock.patch("ledger.reports.year_by_category", side_effect=RuntimeError("boom")),                 mock.patch("ledger.health.traceback.print_exc"):
            status, code, values = health.check_pages()
        self.assertEqual((status, code), (health.PROBLEM, "pages_broken"))
        self.assertIn("alex /reports/ (RuntimeError: boom)", values["pages"])

    def test_offsite_copy_on_google_drive(self):
        tmp = Path(tempfile.mkdtemp())
        status_file = tmp / "offsite.json"
        now = timezone.now()
        with override_settings(DATA_DIR=tmp):
            self.assertEqual(health.check_offsite()[:2], (health.WARNING, "offsite_missing"))
            status_file.write_text(json.dumps({"at": "2026-12-02T01:45:00Z", "ok": False,
                                               "error": "upload: quota"}), encoding="utf-8")
            self.assertEqual(health.check_offsite(), (health.PROBLEM, "offsite_failed",
                                                      {"detail": "upload: quota"}))
            at = (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
            status_file.write_text(json.dumps({"at": at, "ok": True}), encoding="utf-8")
            self.assertEqual(health.check_offsite(now)[0], health.OK)
            self.assertEqual(health.check_offsite(now + timedelta(days=2))[:2],
                             (health.WARNING, "offsite_age"))
            status_file.write_text("not json", encoding="utf-8")
            self.assertEqual(health.check_offsite()[1], "offsite_missing")
        self.assertIn("Google Drive failed: upload: quota",
                      health.describe("offsite_failed", {"detail": "upload: quota"}))

    def test_sd_card_signs_of_failing(self):
        tmp = Path(tempfile.mkdtemp())
        status_file = tmp / "disk.json"
        now = timezone.now()
        at = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def write(**values):
            status_file.write_text(json.dumps({"at": at, "errors": 0, "readonly": False,
                                               "written_gb_day": 4.5, **values}), encoding="utf-8")

        with override_settings(DATA_DIR=tmp):
            self.assertEqual(health.check_disk_health()[:2], (health.WARNING, "sdcard_missing"))
            write()
            self.assertEqual(health.check_disk_health(now), (health.OK, "sdcard", {"gb_day": 4.5}))
            self.assertEqual(health.check_disk_health(now + timedelta(days=2))[:2],
                             (health.WARNING, "sdcard_age"))
            write(errors=3, last="I/O error, dev mmcblk0, sector 123")
            self.assertEqual(health.check_disk_health(now), (
                health.PROBLEM, "sdcard_errors", {"n": 3, "last": "I/O error, dev mmcblk0, sector 123"}))
            write(readonly=True)
            self.assertEqual(health.check_disk_health(now)[:2], (health.PROBLEM, "sdcard_readonly"))
            status_file.write_text("{}", encoding="utf-8")
            self.assertEqual(health.check_disk_health()[1], "sdcard_missing")
        self.assertIn("3 disk errors", health.describe("sdcard_errors", {"n": 3, "last": "x"}))

    def test_summary_lists_problems_and_old_checks(self):
        tmp = Path(tempfile.mkdtemp())
        report = {"checked_at": (timezone.now() - timedelta(days=5)).isoformat(),
                  "results": [{"status": "problem", "code": "backup_missing", "values": {}},
                              {"status": "ok", "code": "database", "values": {}}]}
        (tmp / "health.json").write_text(json.dumps(report), encoding="utf-8")
        with override_settings(DATA_DIR=tmp):
            lines = health.summary()
        self.assertEqual(len(lines), 2)
        self.assertIn("No backup found.", lines)
        with override_settings(DATA_DIR=Path(tempfile.mkdtemp())):
            self.assertEqual(health.summary(), [])               # no report yet


@override_settings(MEDIA_ROOT=MEDIA)
class DocumentEdgeTests(Base):
    def setUp(self):
        super().setUp()
        self.login()

    def upload(self, name, body, **extra):
        return self.client.post(reverse("document_upload"), {
            "account": self.fineco.pk, "kind": "", **extra,
            "files": [SimpleUploadedFile(name, body)] if name else []})

    def test_upload_without_files_or_bad_account(self):
        resp = self.upload(None, None)
        self.assertRedirects(resp, reverse("review") + "#documents", fetch_redirect_response=False)
        self.assertFalse(BankDocument.objects.exists())
        resp = self.client.post(reverse("document_upload"), {"account": "abc"})
        self.assertEqual(resp.status_code, 404)

    def test_text_file_opens_as_utf8(self):
        self.upload("notes.txt", "Caffè".encode())
        doc = BankDocument.objects.get()
        resp = self.client.get(reverse("document_open", args=[doc.pk]))
        self.assertEqual(resp["Content-Type"], "text/plain; charset=utf-8")

    def test_unreadable_reasons(self):
        self.upload("2026 Q1.pdf", b"%PDF-1.4 broken")
        doc = BankDocument.objects.get()
        res = doc_check.check(doc, self.me)
        self.assertFalse(res.ok)
        self.assertEqual(res.reason, "format")
        Path(doc.file.path).unlink()                              # the file is gone from the disk
        self.assertEqual(doc_check.check(doc, self.me).reason, "missing")

    def test_statement_balances_on_the_review(self):
        self.upload("2026 Q1.pdf", b"%PDF-1.4 x")
        doc = BankDocument.objects.get()
        t = tx(self.fineco, date(2026, 2, 1), "-10", "Shop")
        st = statement([ParsedLine(date=date(2026, 2, 1), amount=D("-10"), description="Shop")],
                       opening="0.00")
        st.period_start, st.period_end = date(2026, 1, 1), date(2026, 3, 31)
        with mock.patch.object(doc_check, "read", return_value=("fake", st)):
            self.client.get(reverse("document_check", args=[doc.pk]))
        info = self.client.get(reverse("review"), {"doc": doc.pk}).context["doc_info"]
        self.assertEqual([(b["file"], b["app"], b["same"]) for b in info["balances"]],
                         [(D("0.00"), D("0.00"), True), (D("-10.00"), D("-10.00"), True)])
        self.assertEqual(info["found"], 1)
        self.assertTrue(t.pk in doc.__class__.objects.get().check_result["matched_ids"])

    def test_import_from_a_document_that_is_rejected(self):
        self.upload("export.csv", b"a,b\n1,2\n", kind="movements")
        doc = BankDocument.objects.get()
        resp = self.client.post(reverse("document_import", args=[doc.pk]))
        self.assertRedirects(resp, reverse("review") + f"?doc={doc.pk}",
                             fetch_redirect_response=False)
        self.assertFalse(ImportBatch.objects.exists())


class LogFilterTests(SimpleTestCase):
    def test_request_on_the_record_is_used_outside_a_request(self):
        import logging

        from django.test import RequestFactory
        req = RequestFactory().get("/x/")
        req.user = mock.Mock(is_authenticated=True, get_username=lambda: "alex")
        rec = logging.LogRecord("django.request", logging.ERROR, "", 0, "boom", None, None)
        rec.request = req
        logs.ContextFilter().filter(rec)
        self.assertEqual(rec.where, "alex GET /x/")

    def test_unreadable_timestamps_are_skipped(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "logs").mkdir()
        (tmp / "logs" / "app.log").write_text(
            "2026-13-45 99:00:00 ERROR x [-] bad date\n", encoding="utf-8")
        with override_settings(DATA_DIR=tmp):
            self.assertEqual(logs.recent_errors(), (0, ""))


@override_settings(MEDIA_ROOT=MEDIA)
class PartialImportTests(Base):
    """Import a few rows at a time: the rest waits in the preview."""

    LINES = [ParsedLine(date=date(2026, 7, 2), amount=D("-12.50"), description="Shop"),
             ParsedLine(date=date(2026, 7, 3), amount=D("-3.00"), description="Coffee"),
             ParsedLine(date=date(2026, 7, 4), amount=D("100.00"), description="Refund")]

    def setUp(self):
        super().setUp()
        self.login()
        self.parse = lambda f, password=None: statement(self.LINES)

    def preview(self, content=b"%PDF same file"):
        with mock.patch.dict(importing.PARSERS, {"fake": self.parse}):
            return importing.create_preview(user=self.me, account=self.fineco, parser="fake",
                                            uploaded_file=SimpleUploadedFile("s.pdf", content))

    def post(self, batch, **data):
        return self.client.post(reverse("import_detail", args=[batch.pk]), data)

    def line(self, batch, description):
        return batch.lines.get(description=description)

    def test_only_one_row(self):
        batch = self.preview()
        self.post(batch, only=self.line(batch, "Coffee").pk)
        self.assertEqual(list(Transaction.objects.values_list("bank_description", flat=True)),
                         ["Coffee"])
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.PREVIEW)                # the rest waits
        resp = self.client.get(reverse("import_detail", args=[batch.pk]))
        self.assertContains(resp, "Partly imported: 1 of 3")
        self.assertContains(resp, "Finish, leave the rest")
        self.assertNotContains(resp, 'name="cancel"')                       # nothing to throw away

    def test_ticked_rows_then_the_rest_closes_it(self):
        batch = self.preview()
        shop, coffee, refund = (self.line(batch, d) for d in ("Shop", "Coffee", "Refund"))
        self.post(batch, picked="1", pick=[shop.pk, refund.pk])
        self.assertEqual(Transaction.objects.count(), 2)
        self.post(batch, picked="1", pick=[coffee.pk, shop.pk])             # shop: not twice
        self.assertEqual(Transaction.objects.count(), 3)
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.CONFIRMED)
        self.post(batch, picked="1", pick=[shop.pk])                        # closed: nothing more
        self.assertEqual(Transaction.objects.count(), 3)

    def test_nothing_ticked(self):
        batch = self.preview()
        self.post(batch, picked="1")
        self.assertFalse(Transaction.objects.exists())

    def test_the_category_list_is_sent_once(self):
        from .models import Category
        life = Category.objects.create(name_en="Life")
        for n in range(12):
            Category.objects.create(name_en=f"Thing {n}", parent=life)
        food = Category.objects.create(name_en="Food", parent=life)
        batch = self.preview()
        batch.lines.filter(description="Coffee").update(category=food)
        html = self.client.get(reverse("import_detail", args=[batch.pk])).content.decode()
        self.assertEqual(html.count("Thing 7"), 1)                  # once, in the template
        self.assertEqual(html.count('data-options="cat-options"'), 3)
        self.assertIn('<template id="cat-options">', html)
        coffee = self.line(batch, "Coffee")
        self.assertRegex(html, rf'name="cat_{coffee.pk}"[^>]*>\s*<option value="">[^<]*</option>\s*'
                               rf'<option value="{food.pk}" selected>')

    def test_category_is_kept_for_the_row_imported(self):
        from .models import Category
        food = Category.objects.create(name_en="Food", parent=Category.objects.create(name_en="Life"))
        batch = self.preview()
        coffee = self.line(batch, "Coffee")
        self.post(batch, only=coffee.pk, **{f"cat_{coffee.pk}": food.pk})
        self.assertEqual(Transaction.objects.get().category, food)

    def test_finish_keeps_what_was_imported_and_the_file_can_come_back(self):
        batch = self.preview()
        self.post(batch, only=self.line(batch, "Coffee").pk)
        self.post(batch, cancel="1")                       # after a partial import: finish, not delete
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.CONFIRMED)
        self.assertEqual(Transaction.objects.count(), 1)
        again = self.preview()                             # the same file: allowed, rows left out
        self.assertEqual(sorted(again.lines.values_list("action", flat=True)),
                         ["duplicate", "new", "new"])
        self.post(again)                                   # import everything left
        self.assertEqual(Transaction.objects.count(), 3)
        with self.assertRaisesRegex(importing.ImportRejected, "already been imported"):
            self.preview()                                 # now complete: refused

    def test_opening_balance_only_on_the_first_part(self):
        self.fineco.opening_balance = D("0")
        self.fineco.save()
        batch = self.preview()
        self.post(batch, only=self.line(batch, "Shop").pk, set_opening="1")
        self.fineco.refresh_from_db()
        self.assertEqual(self.fineco.opening_balance, D("100.00"))
        self.fineco.opening_balance = D("5")
        self.fineco.save()
        self.post(batch, set_opening="1")
        self.fineco.refresh_from_db()
        self.assertEqual(self.fineco.opening_balance, D("5"))           # not set again


class ReviewBalanceTests(Base):
    """Review shows the account balance after each row: with every movement,
    and with only the confirmed ones."""

    def setUp(self):
        super().setUp()
        self.fineco.opening_balance = D("50")
        self.fineco.save()
        self.a = tx(self.fineco, date(2026, 3, 1), "-20", "A", confirmed=True)
        self.b = tx(self.fineco, date(2026, 3, 1), "-40", "B")          # same day, entered later
        self.c = tx(self.fineco, date(2026, 3, 5), "100", "C", confirmed=True)
        self.other = type(self.fineco).objects.create(name="Hype", currency="EUR", owner=self.me)
        self.h = tx(self.other, date(2026, 3, 2), "-5", "H")
        self.login()

    def test_running_balances(self):
        from . import balances
        got = balances.running([self.c, self.a, self.b, self.h])
        self.assertEqual(got[self.a.pk], (D("30"), D("30")))
        self.assertEqual(got[self.b.pk], (D("-10"), D("30")))           # goes under zero
        self.assertEqual(got[self.c.pk], (D("90"), D("130")))
        self.assertEqual(got[self.h.pk], (D("-5"), D("0")))             # its own account
        self.assertEqual(balances.running([]), {})

    def test_on_the_review_page_in_any_order(self):
        for sort in ("old", "new", "big"):
            with self.subTest(sort=sort):
                page = self.client.get(reverse("review"), {"sort": sort}).context["page"]
                rows = {t.description: (t.balance_all, t.balance_checked) for t in page}
                self.assertEqual(rows["B"], (D("-10"), D("30")))
                self.assertEqual(rows["C"], (D("90"), D("130")))
        html = self.client.get(reverse("review")).content.decode()
        self.assertIn("r-bal below", html)                              # under zero in red
        self.assertIn("Confirmed balance", html)

    def test_filters_do_not_change_the_balance(self):
        page = self.client.get(reverse("review"), {"q": "C"}).context["page"]
        self.assertEqual([(t.description, t.balance_all) for t in page], [("C", D("90"))])


class CryptoAmountTests(Base):
    """0.12345 ETH: crypto amounts keep their decimals."""

    def setUp(self):
        super().setUp()
        Account = type(self.fineco)
        self.eth = Account.objects.create(name="ETH", currency="EUR", owner=self.me,
                                          kind=Account.CRYPTO, is_active=False)
        self.inst = Instrument.objects.create(name="ETH", currency="EUR", kind=Instrument.CRYPTO,
                                              price_symbol="ETH-EUR")
        self.login()

    def test_original_amount_with_eight_decimals(self):
        t = tx(self.eth, date(2024, 3, 26), "2952.52", "Hype to ETH")
        resp = self.client.post(reverse("transaction_edit", args=[t.pk]), {
            "direction": "in", "amount_abs": "2952.52", "date": "2024-03-26",
            "account": self.eth.pk, "description": "Hype to ETH", "original_currency": "ETH",
            "original_abs": "0.12345", "note": ""})
        self.assertEqual(resp.status_code, 302, getattr(resp, "context", None) and resp.context["form"].errors)
        t.refresh_from_db()
        self.assertEqual((t.original_amount, t.original_currency), (D("0.12345"), "ETH"))
        html = self.client.get(reverse("review")).content.decode()
        self.assertIn("0.12345 ETH", html)
        self.assertIn("2,952.52", html)                      # normal amounts keep 2 decimals

    def test_exact_filter(self):
        from .templatetags.money import exact
        self.assertEqual(exact(D("0.12345000")), "0.12345")
        self.assertEqual(exact(D("1234.5")), "1,234.50")
        self.assertEqual(exact(D("-0.12345678")), "-0.12345678")
        self.assertEqual(exact(D("0")), "0.00")
        self.assertEqual(exact(None), "")

    def test_edit_an_open_trade_in_the_crypto_account(self):
        from .models import Trade
        trade = Trade.objects.create(account=self.eth, instrument=self.inst, date=date(2024, 3, 26),
                                     side="buy", quantity=D("0.8744"), price=D("0"),
                                     fx_rate=D("1"), counter_value_eur=D("0"), created_by=self.me)
        self.assertContains(self.client.get(reverse("trades")), reverse("trade_edit", args=[trade.pk]))
        resp = self.client.post(reverse("trade_edit", args=[trade.pk]), {
            "account": self.eth.pk, "instrument": self.inst.pk, "date": "2024-03-26", "side": "buy",
            "quantity": "0.12345", "price": "3403.75", "fx_rate": "1", "counter_value_eur": "",
            "margin_pct": "", "note": ""})
        self.assertRedirects(resp, reverse("trades"), fetch_redirect_response=False)
        trade.refresh_from_db()
        self.assertEqual((trade.quantity, trade.counter_value_eur), (D("0.12345"), D("420.19")))
        self.assertContains(self.client.get(reverse("trades")), "0.12345 ETH")

    def _closed_pair(self):
        from .models import Trade
        buy = Trade.objects.create(account=self.eth, instrument=self.inst, date=date(2024, 3, 26),
                                   side="buy", quantity=D("1"), price=D("3000"), fx_rate=D("1"),
                                   counter_value_eur=D("3000"), paired=True,
                                   closed_on=date(2024, 5, 1), created_by=self.me)
        sell = Trade.objects.create(account=self.eth, instrument=self.inst, date=date(2024, 5, 1),
                                    side="sell", quantity=D("1"), price=D("3100"), fx_rate=D("1"),
                                    counter_value_eur=D("3100"), paired=True, created_by=self.me)
        return buy, sell

    def post_trade(self, trade, **change):
        data = {"account": self.eth.pk, "instrument": self.inst.pk,
                "date": trade.date.isoformat(), "side": trade.side,
                "quantity": str(trade.quantity), "price": str(trade.price), "fx_rate": "1",
                "counter_value_eur": "", "margin_pct": "", "note": ""}
        data.update(change)
        return self.client.post(reverse("trade_edit", args=[trade.pk]), data)

    def test_a_closed_trade_can_be_corrected_and_is_paired_again(self):
        from .models import Trade
        buy, sell = self._closed_pair()
        self.assertContains(self.client.get(reverse("trades")), reverse("trade_edit", args=[sell.pk]))
        # The sale was of half: the buy is split, half stays open.
        resp = self.post_trade(sell, quantity="0.5", date="2024-05-02")
        self.assertRedirects(resp, reverse("trades"), fetch_redirect_response=False)
        rows = sorted(Trade.objects.filter(side="buy").values_list("quantity", "paired", "closed_on"))
        self.assertEqual(rows, [(D("0.5"), False, None), (D("0.5"), True, date(2024, 5, 2))])
        sell.refresh_from_db()
        self.assertTrue(sell.paired)
        # The buy itself changed: the pairing is done again.
        opened = Trade.objects.get(side="buy", paired=False)
        self.post_trade(opened, price="2900")
        self.assertEqual(Trade.objects.filter(side="buy", paired=False).count(), 1)

    def test_deleting_the_sale_opens_the_buy_again(self):
        buy, sell = self._closed_pair()
        self.client.post(reverse("trade_edit", args=[sell.pk]), {"delete": "1"})
        buy.refresh_from_db()
        self.assertEqual((buy.paired, buy.closed_on), (False, None))

    def test_other_people_cannot_edit(self):
        buy, _ = self._closed_pair()
        self.login("partner")
        self.assertEqual(self.client.get(reverse("trade_edit", args=[buy.pk])).status_code, 404)

    def test_delete_an_open_trade(self):
        from .models import Trade
        trade = Trade.objects.create(account=self.eth, instrument=self.inst, date=date(2024, 3, 26),
                                     side="buy", quantity=D("1"), price=D("1"), fx_rate=D("1"),
                                     counter_value_eur=D("1"), created_by=self.me)
        self.client.post(reverse("trade_edit", args=[trade.pk]), {"delete": "1"})
        self.assertFalse(Trade.objects.exists())

    def test_new_trade_form_offers_the_crypto_account(self):
        form = self.client.get(reverse("trades")).context["form"]
        self.assertIn(self.eth, list(form.fields["account"].queryset))


    def test_a_lone_buy_marked_paired_can_be_corrected(self):
        """The Sheets history marked the only ETH buy as paired."""
        from .models import Trade
        trade = Trade.objects.create(account=self.eth, instrument=self.inst, date=date(2024, 3, 26),
                                     side="buy", quantity=D("0.8744"), price=D("0"), fx_rate=D("1"),
                                     counter_value_eur=D("0"), paired=True, created_by=self.me)
        self.assertContains(self.client.get(reverse("trades")), reverse("trade_edit", args=[trade.pk]))
        self.client.post(reverse("trade_edit", args=[trade.pk]), {
            "account": self.eth.pk, "instrument": self.inst.pk, "date": "2024-03-26", "side": "buy",
            "quantity": "0.12345", "price": "3403.75", "fx_rate": "1", "counter_value_eur": "",
            "margin_pct": "", "note": ""})
        trade.refresh_from_db()
        self.assertEqual((trade.quantity, trade.paired), (D("0.12345"), False))


    def test_counter_value_follows_an_edited_price(self):
        from .models import Trade
        trade = Trade.objects.create(account=self.eth, instrument=self.inst, date=date(2024, 3, 26),
                                     side="buy", quantity=D("0.8744"), price=D("0"), fx_rate=D("1"),
                                     counter_value_eur=D("0"), created_by=self.me)
        self.client.post(reverse("trade_edit", args=[trade.pk]), {
            "account": self.eth.pk, "instrument": self.inst.pk, "date": "2024-03-26", "side": "buy",
            "quantity": "0.12345", "price": "3403.75", "fx_rate": "1", "counter_value_eur": "0.00",
            "margin_pct": "", "note": ""})
        trade.refresh_from_db()
        self.assertEqual(trade.counter_value_eur, D("420.19"))


class OverviewCryptoTests(Base):
    """The crypto account is on the Overview with what it holds and its worth."""

    def setUp(self):
        super().setUp()
        from .models import Price, Trade
        Account = type(self.fineco)
        self.eth = Account.objects.create(name="ETH wallet", currency="EUR", owner=self.me,
                                          kind=Account.CRYPTO, is_active=False)
        self.inst = Instrument.objects.create(name="ETH", currency="EUR", kind=Instrument.CRYPTO)
        Trade.objects.create(account=self.eth, instrument=self.inst, date=date(2024, 3, 26),
                             side="buy", quantity=D("0.12345"), price=D("3403.75"), fx_rate=D("1"),
                             counter_value_eur=D("420.19"), paired=True, created_by=self.me)
        Price.objects.create(instrument=self.inst, date=timezone.localdate() - timedelta(days=1),
                             close=D("1561"))
        self.login()

    def test_tile_shows_quantity_and_value(self):
        resp = self.client.get(reverse("home"))
        html = resp.content.decode()
        self.assertIn("ETH wallet", html)
        self.assertIn("0.12345</b> ETH", html)
        self.assertIn("≈ 192.71 EUR", html)                     # 0.12345 x 1561
        self.assertEqual(resp.context["total"], D("192.71"))      # Fineco is empty here

    def test_hidden_from_the_overview_or_sold(self):
        from .models import Trade
        self.eth.show_on_overview = False
        self.eth.save()
        self.assertNotIn("ETH wallet", self.client.get(reverse("home")).content.decode())
        self.eth.show_on_overview = True
        self.eth.save()
        Trade.objects.create(account=self.eth, instrument=self.inst, date=date(2024, 6, 1), side="sell",
                             quantity=D("0.12345"), price=D("3000"), fx_rate=D("1"),
                             counter_value_eur=D("2602.32"), created_by=self.me)
        self.assertNotIn("ETH wallet", self.client.get(reverse("home")).content.decode())

    def test_no_price_yet(self):
        from .models import Price
        Price.objects.all().delete()
        html = self.client.get(reverse("home")).content.decode()
        self.assertIn("0.12345</b> ETH", html)
        self.assertIn("no price yet", html)

    def test_partner_does_not_see_my_personal_wallet(self):
        self.login("partner")
        self.assertNotIn("ETH wallet", self.client.get(reverse("home")).content.decode())


class EthAccountTests(Base):
    """An account in ETH: 0.12345 ETH, worth the daily ETH price."""

    def setUp(self):
        super().setUp()
        from .models import FxRate, Price
        Account = type(self.fineco)
        self.eth = Account.objects.create(name="ETH", currency="ETH", owner=self.me,
                                          kind=Account.CRYPTO, is_active=True)
        self.inst = Instrument.objects.create(name="ETH", currency="EUR", kind=Instrument.CRYPTO,
                                              price_symbol="ETH-EUR")
        self.day = timezone.localdate() - timedelta(days=1)
        Price.objects.create(instrument=self.inst, date=self.day, close=D("1561"))
        FxRate.objects.create(date=self.day, base="EUR", quote="THB", rate=D("38"))
        self.t = tx(self.eth, date(2024, 3, 26), "0.87", "Hype to ETH")
        self.login()

    def edit_amount(self, account, value, t=None):
        t = t or self.t
        return self.client.post(reverse("transaction_edit", args=[t.pk]), {
            "direction": "in", "amount_abs": value, "date": "2024-03-26", "account": account.pk,
            "description": "Hype to ETH", "original_currency": account.currency,
            "original_abs": "", "note": ""})

    def test_amount_with_eight_decimals_only_on_crypto_accounts(self):
        self.assertEqual(self.edit_amount(self.eth, "0.12345").status_code, 302)
        self.t.refresh_from_db()
        self.assertEqual((self.t.amount, self.t.original_amount), (D("0.12345"), D("0.12345")))
        self.assertEqual(self.eth.balance(), D("0.12345"))
        euro = tx(self.fineco, date(2024, 3, 26), "5", "Coffee")
        resp = self.edit_amount(self.fineco, "1.234", t=euro)
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, "At most 2 decimals", status_code=400)

    def test_eth_is_valued_at_its_price(self):
        from . import fx
        self.edit_amount(self.eth, "0.12345")
        self.assertEqual(fx.rate_on("ETH", "EUR", self.day), D("1561"))
        self.assertEqual(fx.rate_on("ETH", "THB", self.day), D("59318"))
        self.assertEqual(fx.convert(D("0.12345"), "ETH", "EUR", self.day), D("192.71"))
        self.assertAlmostEqual(float(fx.rate_on("EUR", "ETH", self.day)), 1 / 1561, places=10)
        with self.assertRaises(fx.RateNotFound):
            fx.rate_on("ETH", "EUR", date(2020, 1, 1))              # no price that early

    def test_overview_and_net_worth(self):
        self.edit_amount(self.eth, "0.12345")
        resp = self.client.get(reverse("home"))
        html = resp.content.decode()
        self.assertIn("0.12345</b> ETH", html)
        self.assertIn("≈ 192.71 EUR", html)
        from django.contrib.auth import get_user_model
        from . import networth
        valuer = networth.Valuer(get_user_model().objects.get(username="alex"), scope="mine",
                                 target="EUR")
        nw = valuer.at(timezone.localdate())
        eth_rows = [v for acc, bal, v in nw.accounts if acc.pk == self.eth.pk]
        self.assertEqual(eth_rows, [D("192.71")])

    def test_review_shows_the_decimals_and_the_account_form_offers_eth(self):
        self.edit_amount(self.eth, "0.12345")
        html = self.client.get(reverse("review"), {"account": self.eth.pk}).content.decode()
        self.assertIn("0.12345 ETH", html)
        form = self.client.get(reverse("account_edit", args=[self.eth.pk])).context["form"]
        self.assertIn(("ETH", "ETH"), form.fields["currency"].choices)

    def test_quick_add_decimals(self):
        from .forms import QuickAddForm
        base = {"direction": "out", "date": "2026-03-01", "description": "x"}
        ok = QuickAddForm({**base, "amount": "0.01", "currency": "ETH", "account": self.eth.pk},
                          user=self.me)
        self.assertTrue(ok.is_valid(), ok.errors)
        bad = QuickAddForm({**base, "amount": "2.555", "currency": "EUR", "account": self.fineco.pk},
                           user=self.me)
        self.assertFalse(bad.is_valid())


def fineco_movements_xlsx(rows, final="1.000,00"):
    """A Fineco 'Movimenti' export, as the bank builds it."""
    head = [["Conto Corrente: 1234567"], ["Intestazione Conto Corrente: MARIO ROSSI"],
            ["Periodo Dal: 02/09/2026 Al: 01/12/2026"], [None], [f"Saldo Finale: {final}"],
            ["Nota: ..."], [None], ["Risultati Ricerca"], [None],
            ["Data_Operazione", "Data_Valuta", "Entrate", "Uscite", "Descrizione",
             "Descrizione_Completa", "Stato", "Moneymap"]]
    return xlsx(head + rows)


class FinecoExcelTests(Base):
    ROWS = [
        ["-", date(2026, 12, 1), None, -199.00, "VISA DEBIT", "GoPro.com", "Autorizzato", None],
        [date(2026, 12, 1), date(2026, 12, 1), 4.68, None, "Proventi", "Div.su 7,000 USA SP500",
         "Contabilizzato", None],
        [date(2026, 9, 3), date(2026, 9, 1), None, -450.00, "Pagamento Visa Debit",
         "Remitly Cork IE Carta N. ***** 222 Data operazione 01/09/26", "Contabilizzato", "Altre spese"],
    ]

    def test_parser(self):
        from .importers import fineco_xlsx
        f = fineco_movements_xlsx(self.ROWS, final="1.000,00")
        self.assertEqual(detect_format(f), "fineco_xlsx")
        f.seek(0)
        st = fineco_xlsx.parse_xlsx(f)
        self.assertEqual(st.account_ref, "1234567")
        self.assertEqual((st.period_start, st.period_end), (date(2026, 9, 2), date(2026, 12, 1)))
        self.assertEqual([(l.date, l.value_date, str(l.amount)) for l in st.lines],
                         [(date(2026, 9, 3), date(2026, 9, 1), "-450.00"),
                          (date(2026, 12, 1), date(2026, 12, 1), "4.68")])
        self.assertEqual((st.opening_balance, st.closing_balance), (D("1445.32"), D("1000.00")))
        self.assertEqual(st.check_balances(), D("0"))
        self.assertIn("not booked yet", st.notes[0])                    # the GoPro payment

    def test_account_number_matches_the_iban(self):
        self.fineco.bank_ref = "IT60X0542811101000001234567"
        self.fineco.save()
        self.assertTrue(self.fineco.matches_ref("1234567"))
        self.assertTrue(self.fineco.matches_ref("IT60 X054 2811 1010 0000 1234 567"))
        self.assertFalse(self.fineco.matches_ref("7654321"))
        self.assertFalse(self.fineco.matches_ref("892"))                # too short to be sure

    @override_settings(MEDIA_ROOT=MEDIA)
    def test_rows_imported_from_the_pdf_are_not_added_again(self):
        from .importers import PARSERS
        self.fineco.bank_ref = "IT60X0542811101000001234567"
        self.fineco.save()
        # Imported earlier from the PDF statement, with a slightly different text.
        tx(self.fineco, date(2026, 9, 3), "-450.00", "Remitly", fingerprint="pdf|remitly cork ie|1",
           bank_description="Remitly Cork Ie Carta N. ***** 222 Data Operazione 01/09/26 X")
        f = fineco_movements_xlsx(self.ROWS)
        batch = importing.create_preview(user=self.me, account=None,
                                         uploaded_file=SimpleUploadedFile("movements_20261201.xlsx", f.read()))
        self.assertEqual(batch.account, self.fineco)                     # found by the account number
        actions = {l.description[:7]: l.action for l in batch.lines.all()}
        self.assertEqual(actions, {"Remitly": "duplicate", "Div.su ": "new"})
        self.assertIn("fineco_xlsx", PARSERS)


def locked_pdf(password):
    """A one-page PDF protected by `password` (made up for the tests)."""
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    w.encrypt(password)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


@override_settings(MEDIA_ROOT=MEDIA)
class LockedDocumentTests(Base):
    def setUp(self):
        super().setUp()
        self.login()
        self.client.post(reverse("document_upload"), {
            "account": self.fineco.pk, "kind": "",
            "files": [SimpleUploadedFile("AcctSt_Jan26.pdf", locked_pdf("test-pw-123"))]})
        self.doc = BankDocument.objects.get()

    def test_name_gives_the_month(self):
        self.assertEqual((self.doc.period_start, self.doc.period_end),
                         (date(2026, 1, 1), date(2026, 1, 31)))

    def test_password_box_and_it_is_never_stored(self):
        html = self.client.get(reverse("review"), {"doc": self.doc.pk}).content.decode()
        self.assertIn('name="password"', html)
        resp = self.client.post(reverse("document_check", args=[self.doc.pk]), {"password": "wrong"})
        self.assertRedirects(resp, reverse("review") + f"?doc={self.doc.pk}",
                             fetch_redirect_response=False)
        self.doc.refresh_from_db()
        self.assertEqual(self.doc.check_result["reason"], "password")
        self.client.post(reverse("document_check", args=[self.doc.pk]), {"password": "test-pw-123"})
        self.doc.refresh_from_db()
        # Opened (a blank page is no known statement), flagged as protected, password not kept.
        self.assertEqual(self.doc.check_result["reason"], "format")
        self.assertTrue(self.doc.check_result.get("protected"))
        self.assertNotIn("test-pw-123", json.dumps(self.doc.check_result))


class LoadFolderTests(SimpleTestCase):
    def test_aliases_subfolders_and_unlocked_copies(self):
        from .management.commands.load_documents import ALIASES, files_to_keep
        root = Path(tempfile.mkdtemp())
        (root / "2026").mkdir()
        for name in ("2026/AcctSt_Jan26.pdf", "2026/AcctSt_Jan26_unlocked.pdf", "2026/AcctSt_Feb26.pdf",
                     "notes.txt"):
            (root / name).write_bytes(b"x")
        kept = sorted(p.relative_to(root).as_posix() for p in files_to_keep(root))
        self.assertEqual(kept, ["2026/AcctSt_Feb26.pdf", "2026/AcctSt_Jan26_unlocked.pdf", "notes.txt"])
        self.assertEqual(ALIASES["kasikorn bank"], "KBank")
        self.assertEqual(ALIASES["krungsri bank"], "Krungsri")


class ThaiNameTests(SimpleTestCase):
    def test_thai_bank_file_names(self):
        from .documents import guess
        self.assertEqual(guess("STM_SA0001_01DEC25_31MAY26.pdf")[1:], (date(2025, 12, 1), date(2026, 5, 31)))
        self.assertEqual(guess("AcctSt_Dec25_unlocked.pdf")[1:], (date(2025, 12, 1), date(2025, 12, 31)))
        self.assertEqual(guess("movements_20261201.xlsx")[1:], (None, None))


class AppStatusTests(Base):
    """Profile shows the admin how much AI was used and what is left to do."""

    def groq_answer(self, status=200, prompt=1200, completion=300, text=None, left="987"):
        resp = mock.Mock(status_code=status)
        resp.headers = {"x-ratelimit-remaining-requests": left, "x-ratelimit-limit-requests": "1000"}
        resp.text = text or ""
        resp.json.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion}}
        return resp

    @mock.patch.dict(os.environ, {"AI_PROVIDER": "groq", "AI_API_KEY": "test-key"})
    def test_groq_calls_are_counted(self):
        from . import ai
        from .models import AIUsage
        with mock.patch("ledger.ai.requests.post", return_value=self.groq_answer()):
            ai.ask_json("s", "u", {"type": "object"})
            ai.ask_json("s", "u", {"type": "object"})
        with mock.patch("ledger.ai.requests.post",
                        return_value=self.groq_answer(429, text="Limit tokens per day (TPD)")):
            with self.assertRaises(ai.RateLimited):
                ai.ask_json("s", "u", {"type": "object"})
        row = AIUsage.objects.get()
        self.assertEqual((row.requests, row.tokens, row.limited, row.last_limit_daily,
                          row.remaining_requests, row.limit_requests),
                         (3, 3000, 1, True, 987, 1000))
        self.assertEqual(list(row.by_hour.values()), [[3000, 3]])          # this hour

    @mock.patch.dict(os.environ, {"AI_PROVIDER": "groq", "AI_API_KEY": "test-key"})
    def test_profile_card_for_the_admin_only(self):
        from .models import AIUsage
        now = timezone.now().astimezone(timezone.get_fixed_timezone(0))
        AIUsage.objects.create(day=now.date(),
                               provider="groq", model="openai/gpt-oss-120b", requests=40,
                               input_tokens=150000, output_tokens=40000,
                               by_hour={str(now.hour): [190000, 40]})
        self.login()
        resp = self.client.get(reverse("profile"))
        html = resp.content.decode()
        self.assertIn("App status", html)
        self.assertIn("190,000 / 200,000", html)                         # tokens, last 24 hours
        self.assertIn("Tokens, last 24 hours", html)
        self.assertEqual(resp.context["status"]["ai"]["today"]["token_pct"], 95)
        self.assertIn("meter high", html)                                # nearly at the limit
        self.assertEqual(len(resp.context["status"]["ai"]["days"]), 7)
        langs = {l["code"]: l for l in resp.context["status"]["languages"]}
        self.assertEqual(langs["it"]["missing"], 0)                      # all translated
        self.login("partner")
        resp = self.client.get(reverse("profile"))
        self.assertIsNone(resp.context["status"])
        self.assertNotIn("App status", resp.content.decode())

    def test_recording_never_breaks_a_call(self):
        from . import ai
        with mock.patch("ledger.models.AIUsage.objects.get_or_create", side_effect=RuntimeError("db")):
            ai.record(10, 5)                                              # no exception


class ReviewFindingsTests(Base):
    """The fixes of the code review of 2 December 2026."""

    def test_quick_add_in_euro_into_the_eth_account_keeps_8_decimals(self):
        from .models import FxRate, Price
        from .services import add_transaction
        Account = type(self.fineco)
        eth = Account.objects.create(name="ETH", currency="ETH", owner=self.me, kind=Account.CRYPTO)
        inst = Instrument.objects.create(name="ETH", currency="EUR", kind=Instrument.CRYPTO)
        Price.objects.create(instrument=inst, date=date(2026, 3, 1), close=D("1561"))
        FxRate.objects.create(date=date(2026, 3, 1), base="EUR", quote="THB", rate=D("38"))
        t, _new = add_transaction(user=self.me, account=eth, date=date(2026, 3, 1), direction="in",
                                  amount="100", currency="EUR")
        self.assertEqual(t.amount, D("0.06406150"))                     # not 0.06
        t2, _new = add_transaction(user=self.me, account=self.fineco, date=date(2026, 3, 1),
                                   direction="out", amount="100", currency="THB")
        self.assertEqual(t2.amount, D("-2.63"))                         # cents as before

    def test_quick_add_crypto_amount_from_a_euro_account(self):
        from .forms import QuickAddForm
        Instrument.objects.create(name="ETH", currency="EUR", kind=Instrument.CRYPTO)
        Account = type(self.fineco)
        Account.objects.create(name="ETH", currency="ETH", owner=self.me, kind=Account.CRYPTO)
        form = QuickAddForm({"direction": "out", "date": "2026-03-01", "description": "x",
                             "amount": "0.012", "currency": "ETH", "account": self.fineco.pk},
                            user=self.me)
        self.assertTrue(form.is_valid(), form.errors)

    def test_krungsri_number_in_the_description(self):
        import contextlib

        from .importers import thai_pdf
        page = mock.Mock()
        page.extract_text.return_value = (
            "Account No. 123-4-56789-0\nPeriod 01/01/2026 - 31/01/2026\n"
            "Date/Time Transaction Withdrawal/Deposit Channel Description\n"
            "02/01/2026 10:00:00 Transfer Deposit 100.00 100.00 MOBILE From X1\n"
            "03/01/2026 11:00:00 Payment - QR P... 64.00 36.00 MOBILE SHOP Ref 120.00\n"
            "Total Withdrawal 1 items 64.00\nTotal Deposit 1 items 100.00\n"
            "Bank of Ayudhya Public Company Limited.\n")
        pdf = mock.Mock(pages=[page])
        with mock.patch.object(thai_pdf, "open_pdf", lambda f, p=None: contextlib.nullcontext(pdf)):
            st = thai_pdf.parse_krungsri_pdf(io.BytesIO(b""))
        self.assertEqual([str(l.amount) for l in st.lines], ["100.00", "-64.00"])
        self.assertIn("Ref 120.00", st.lines[1].description)
        self.assertEqual(st.closing_balance, D("36.00"))

    def test_database_waits_for_the_lock(self):
        from django.conf import settings
        self.assertGreaterEqual(settings.DATABASES["default"]["OPTIONS"]["timeout"], 20)

    def test_browser_errors_of_other_scripts_are_warnings(self):
        import logging
        from django.core.cache import cache
        cache.clear()
        self.login()
        seen = []
        handler = logging.Handler()
        handler.emit = lambda record: seen.append(record.levelname)
        logging.getLogger("ledger.client").addHandler(handler)
        try:
            for body in ({"message": "TypeError", "source": "https://site/static/js/app.abc.js"},
                         {"message": "x is not defined", "source": "chrome-extension://abc/x.js"},
                         {"message": "ResizeObserver loop limit exceeded",
                          "source": "https://site/static/js/app.js"}):
                self.client.post(reverse("client_error"), json.dumps(body),
                                 content_type="application/json")
        finally:
            logging.getLogger("ledger.client").removeHandler(handler)
        self.assertEqual(seen, ["ERROR", "WARNING", "WARNING"])

    def test_ai_usage_counted_when_another_process_made_the_row(self):
        from django.db import IntegrityError

        from . import ai
        from .models import AIUsage
        with mock.patch.dict(os.environ, {"AI_PROVIDER": "groq", "AI_API_KEY": "k"}):
            ai.record(10, 5)                                             # today's row exists now
            with mock.patch("ledger.models.AIUsage.objects.get_or_create",
                            side_effect=IntegrityError("unique")):
                ai.record(20, 5)
        self.assertEqual((AIUsage.objects.get().requests, AIUsage.objects.get().tokens), (2, 40))

    def test_overview_shows_0_not_signed_zeros(self):
        from unittest import mock as m
        self.login()
        with m.patch("ledger.views.timezone.localdate", return_value=date(2030, 1, 1)):
            html = self.client.get(reverse("home")).content.decode()
        self.assertNotIn("+0.00", html)
        self.assertNotIn("−0.00", html)


@override_settings(MEDIA_ROOT=MEDIA)
class StaleConfirmTests(Base):
    def test_only_movements_unchanged_since_the_check_are_confirmed(self):
        from .tests_documents import HYPE_CSV
        a = tx(self.fineco, date(2025, 5, 11), "-17.52", "Shop")
        b = tx(self.fineco, date(2025, 5, 1), "-1", "Fee")
        self.login()
        self.client.post(reverse("document_upload"), {
            "account": self.fineco.pk, "kind": "",
            "files": [SimpleUploadedFile("Lista movimenti 01 Gen 2025 - 31 Dic 2025.csv",
                                         HYPE_CSV.encode())]})
        doc = BankDocument.objects.get()
        self.client.get(reverse("review"), {"doc": doc.pk})              # the check
        Transaction.objects.filter(pk=b.pk).update(amount=D("-10"))      # edited after the check
        resp = self.client.post(reverse("review") + f"?doc={doc.pk}", {"confirm_doc": "1"}, follow=True)
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.confirmed, b.confirmed), (True, False))
        self.assertContains(resp, "changed since the check")


class PhoneAndWidgetTests(Base):
    def test_new_key_gives_a_ready_iphone_script(self):
        self.login()
        resp = self.client.post(reverse("profile"), {"new_key": "1", "key_name": "iPhone"},
                                secure=True, HTTP_HOST="localhost")
        script = resp.context["widget_script"]
        raw = resp.context["new_key"]
        self.assertIn('const SITE = "https://localhost";', script)
        self.assertIn(f'const KEY = "{raw}";', script)
        self.assertIn("Script.setWidget", script)
        self.assertContains(resp, 'id="copy-script"')
        self.assertNotContains(self.client.get(reverse("profile")), 'id="widget-script"')  # only once

    def test_review_rows_have_the_phone_card_cells(self):
        tx(self.fineco, date(2026, 3, 1), "-5", "Coffee")
        self.login()
        html = self.client.get(reverse("review")).content.decode()
        for cell in ("r-date", "r-acct", "r-desc", "r-cat", "r-amt", "r-bal", "r-cbal", "r-edit"):
            self.assertIn(cell, html)
        self.assertIn('data-label="Confirmed balance"', html)

    def test_new_trade_form_folds_on_a_phone(self):
        self.login()
        html = self.client.get(reverse("trades")).content.decode()
        self.assertIn("data-open-wide", html)


class SpeedTests(Base):
    """Pages read the exchange rates once per view and the Overview keeps its
    transfer count: same results, far fewer queries (phones were slow)."""

    def setUp(self):
        super().setUp()
        from .models import FxRate
        for d, r in ((date(2026, 1, 2), "38.0"), (date(2026, 1, 5), "37.5"), (date(2026, 2, 2), "36.0")):
            FxRate.objects.create(date=d, base="EUR", quote="THB", rate=D(r))
        FxRate.objects.create(date=date(2026, 1, 2), base="EUR", quote="USD", rate=D("1.10"))

    def test_cached_rates_are_the_same_as_the_database(self):
        from datetime import datetime
        from . import fx
        days = [date(2026, 1, 2), date(2026, 1, 4), date(2026, 1, 5), date(2026, 3, 1),
                datetime(2026, 1, 6, 10, 0)]
        pairs = [("EUR", "THB"), ("THB", "EUR"), ("USD", "THB"), ("EUR", "EUR")]
        plain = {(b, q, d): fx.rate_on(b, q, d) for b, q in pairs for d in days}
        with fx.cached():
            cached = {(b, q, d): fx.rate_on(b, q, d) for b, q in pairs for d in days}
            with self.assertNumQueries(0):            # each pair was read once
                again = {(b, q, d): fx.rate_on(b, q, d) for b, q in pairs for d in days}
            self.assertEqual(again, cached)
            with self.assertRaises(fx.RateNotFound):
                fx.rate_on("EUR", "THB", date(2025, 12, 31))     # before the first rate
        self.assertEqual(cached, plain)

    def test_a_new_rate_is_seen_in_the_same_view(self):
        from . import fx
        from .models import FxRate
        with fx.cached():
            self.assertEqual(fx.rate_on("EUR", "THB", date(2026, 3, 1)), D("36.0"))
            FxRate.objects.create(date=date(2026, 3, 1), base="EUR", quote="THB", rate=D("35.0"))
            self.assertEqual(fx.rate_on("EUR", "THB", date(2026, 3, 1)), D("35.0"))

    def test_pages_ask_few_queries(self):
        for i in range(30):
            tx(self.hers, date(2026, 1, 3 + i % 25), f"-{100 + i}", f"Shop {i}")
        self.login()
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for url in (reverse("home"), reverse("reports")):
            with CaptureQueriesContext(connection) as q:
                self.assertEqual(self.client.get(url).status_code, 200)
            fx_queries = [x for x in q.captured_queries if "ledger_fxrate" in x["sql"]]
            self.assertLessEqual(len(fx_queries), 4, url)

    def test_review_suggestions_are_kept_and_fresh(self):
        from django.core.cache import cache
        cache.clear()
        from .models import Account
        other = Account.objects.create(name="Hype", currency="EUR", owner=self.me)
        out = tx(self.fineco, date(2026, 1, 10), "-50", "To Hype")
        tx(other, date(2026, 1, 10), "50", "From Fineco")
        self.login()
        resp = self.client.get(reverse("review"))
        self.assertEqual(resp.context["candidates_total"], 1)
        with mock.patch("ledger.transfers.find_candidates") as again:
            resp = self.client.get(reverse("review") + "?page=1")
            again.assert_not_called()                                 # kept
        self.assertEqual(resp.context["candidates"][0].out_tx.pk, out.pk)
        Transaction.objects.filter(pk=out.pk).update(description="Renamed")    # no signal
        resp = self.client.get(reverse("review"))
        self.assertEqual(resp.context["candidates"][0].out_tx.description, "Renamed")  # read fresh
        TransferDismissal.objects.create(out_tx=out, in_tx=resp.context["candidates"][0].in_tx,
                                         dismissed_by=self.me)
        self.assertEqual(self.client.get(reverse("review")).context["candidates_total"], 0)

    def test_overview_transfer_count_follows_changes(self):
        from django.core.cache import cache
        from . import transfers
        cache.clear()
        out = tx(self.fineco, date(2026, 1, 10), "-50", "To her bank")
        self.assertEqual(transfers.candidate_count(self.me), 0)
        from .models import Account
        other = Account.objects.create(name="Hype", currency="EUR", owner=self.me)
        tx(other, date(2026, 1, 10), "50", "From Fineco")           # a new movement
        self.assertEqual(transfers.candidate_count(self.me), 1)
        with mock.patch("ledger.transfers.find_candidates") as again:
            self.assertEqual(transfers.candidate_count(self.me), 1)    # kept
            again.assert_not_called()
        out.description = "Rent"
        out.save()                                                    # an edit
        with mock.patch("ledger.transfers.find_candidates", return_value=[]) as again:
            self.assertEqual(transfers.candidate_count(self.me), 0)
            again.assert_called_once()


class LikeBeforeTests(Base):
    """Suggestions from earlier movements with the same bank text: shown on
    Review and the edit page, applied only when the user presses Use."""

    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        from .models import Category
        cache.clear()
        food = Category.objects.create(name_en="Food")
        self.fast = Category.objects.create(name_en="Fast food", parent=food)
        self.drinks = Category.objects.create(name_en="Drinks", parent=food)
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.me)

    def bank(self, account, d, amount, bank_text, description="", category=None):
        return tx(account, d, amount, description, bank_description=bank_text, category=category)

    def like(self, t, user=None):
        from . import suggest
        return suggest.like_before(user or self.me, [t]).get(t.pk)

    def test_confirmed_ones_say_so_and_come_first(self):
        # Two wrong guesses of an import (not checked), one checked by hand:
        # the checked one comes first and both say whether they were checked.
        from .models import Transaction
        for day in (1, 2):
            self.bank(self.kbank, date(2026, 5, day), "-60", "PAID REF X9006 GARDEN FOOD PARK",
                      category=self.drinks)
        good = self.bank(self.kbank, date(2026, 5, 3), "-75", "PAID REF X9006 GARDEN FOOD PARK",
                         category=self.fast)
        Transaction.objects.filter(pk=good.pk).update(confirmed=True)
        new = self.bank(self.kbank, date(2026, 5, 9), "-80", "PAID REF X9006 GARDEN FOOD PARK")
        like = self.like(new)
        self.assertEqual([(c.category, c.count, c.confirmed) for c in like.choices],
                         [(self.fast, 1, 1), (self.drinks, 2, 0)])
        self.assertEqual([e[6] for e in like.earlier], [True, False, False])   # newest first
        self.client.login(username="alex", password="pw-test-123456")
        page = self.client.get(reverse("transaction_edit", args=[new.pk])).content.decode()
        self.assertIn("✓ Confirmed", page)
        self.assertIn("To check", page)

    def test_same_shop_another_day(self):
        self.bank(self.kbank, date(2026, 5, 20), "-10.50", "MC DONALD CORNER 20/05/26 12:01",
                  "Mc Donald", self.fast)
        new = self.bank(self.kbank, date(2026, 5, 22), "-6.50", "MC DONALD CORNER 22/05/26 19:40")
        like = self.like(new)
        self.assertTrue(like.sure)
        self.assertEqual((like.choices[0].description, like.choices[0].category),
                         ("Mc Donald", self.fast))
        new.refresh_from_db()
        self.assertIsNone(new.category)                          # only a suggestion

    def test_mixed_answers_most_used_first_and_bank_text_is_not_a_description(self):
        for d, cat in ((1, self.drinks), (2, self.drinks), (3, self.fast)):
            self.bank(self.kbank, date(2026, 5, d), "-50", "Transfer To X9013 MS. JANE DOE+",
                      "", cat)
        new = self.bank(self.kbank, date(2026, 5, 9), "-60", "Transfer To X9013 MS. JANE DOE+")
        like = self.like(new)
        self.assertFalse(like.sure)
        self.assertEqual([(c.category, c.count, c.description) for c in like.choices],
                         [(self.drinks, 2, ""), (self.fast, 1, "")])

    def test_same_account_first_then_others_and_never_hidden_ones(self):
        hype = Account.objects.create(name="Hype", currency="EUR", owner=self.me)
        self.bank(hype, date(2026, 5, 1), "-5", "SMOOTHIE CORNER", "Smoothie", self.drinks)
        new = self.bank(self.kbank, date(2026, 5, 9), "-60", "SMOOTHIE CORNER")
        like = self.like(new)
        self.assertTrue(like.other_account)
        self.bank(self.kbank, date(2026, 5, 2), "-60", "SMOOTHIE CORNER", "Smoothie bar", self.fast)
        from django.core.cache import cache
        cache.clear()
        like = self.like(new)
        self.assertFalse(like.other_account)
        self.assertEqual(like.choices[0].description, "Smoothie bar")
        # Her account: she does not see my hidden account's movements.
        self.bank(self.secret, date(2026, 5, 3), "-1", "SECRET SHOP", "Gift", self.fast)
        hers = self.bank(self.hers, date(2026, 5, 4), "-1", "SECRET SHOP")
        self.assertIsNone(self.like(hers, user=self.her))

    def test_typed_entry_without_bank_text_gets_only_the_category(self):
        tx(self.kbank, date(2026, 5, 1), "-80", "Smoothie Mae Manee", category=self.drinks)
        new = tx(self.kbank, date(2026, 5, 5), "-80", "smoothie mae-manee")
        like = self.like(new)
        self.assertEqual((like.choices[0].category, like.choices[0].description), (self.drinks, ""))

    def test_review_use_and_use_for_all(self):
        self.bank(self.kbank, date(2026, 5, 1), "-60", "PromptPay X9014 SOMSAK", "Smoothie", self.drinks)
        a = self.bank(self.kbank, date(2026, 5, 8), "-60", "PromptPay X9014 SOMSAK")
        b = self.bank(self.kbank, date(2026, 5, 9), "-70", "PromptPay X9014 SOMSAK", "My own words")
        c = self.bank(self.kbank, date(2026, 5, 10), "-80", "PromptPay X9014 SOMSAK")
        other = self.bank(self.fineco, date(2026, 5, 10), "-8", "PromptPay X9014 SOMSAK")
        self.login()
        resp = self.client.get(reverse("review"))
        self.assertContains(resp, "Like before")
        self.assertContains(resp, "Use for all 3")
        self.client.post(reverse("review"), {"use_like": f"{a.pk}:0"})
        a.refresh_from_db(); c.refresh_from_db()
        self.assertEqual((a.category, a.description), (self.drinks, "Smoothie"))
        self.assertIsNone(c.category)
        self.client.post(reverse("review"), {"use_like_all": f"{c.pk}:0"})
        for t in (b, c, other):
            t.refresh_from_db()
        self.assertEqual((c.category, c.description), (self.drinks, "Smoothie"))
        self.assertEqual((b.category, b.description), (self.drinks, "My own words"))  # kept
        self.assertIsNone(other.category)                            # another account
        resp = self.client.post(reverse("review"), {"use_like": f"{a.pk}:7"}, follow=True)
        self.assertContains(resp, "not there any more")

    def test_edit_page_lists_earlier_ones(self):
        self.bank(self.kbank, date(2026, 5, 1), "-60", "PromptPay X9014 SOMSAK", "Smoothie", self.drinks)
        new = self.bank(self.kbank, date(2026, 5, 8), "-60", "PromptPay X9014 SOMSAK")
        self.login()
        resp = self.client.get(reverse("transaction_edit", args=[new.pk]))
        self.assertContains(resp, "Earlier with the same bank text")
        self.assertContains(resp, f'data-description="Smoothie" data-category="{self.drinks.pk}"')

    def test_earlier_ones_open_with_a_way_back(self):
        old = self.bank(self.kbank, date(2026, 5, 1), "-60", "PromptPay X9014 SOMSAK", "Smoothie", self.drinks)
        new = self.bank(self.kbank, date(2026, 5, 8), "-60", "PromptPay X9014 SOMSAK")
        self.login()
        edit = reverse("transaction_edit", args=[new.pk])
        resp = self.client.get(edit + "?panel=1")
        self.assertContains(resp, reverse("transaction_edit", args=[old.pk])
                            + f"?next=/transactions/&from={new.pk}&panel=1")
        back = self.client.get(reverse("transaction_edit", args=[old.pk]) + f"?from={new.pk}&panel=1")
        self.assertContains(back, edit + "?next=/transactions/&panel=1")

    def test_generic_bank_text_gets_no_suggestion(self):
        from .models import Category
        for n in range(5):
            cat = Category.objects.create(name_en=f"Shop {n}", parent=self.fast.parent)
            self.bank(self.kbank, date(2026, 4, 1 + n), "-50", "PMT. PROMPTPAY mPhone", f"Shop {n}", cat)
        for n in range(40):                                # the newest ones all agree
            self.bank(self.kbank, date(2026, 5, 1), "-50", "PMT. PROMPTPAY mPhone", "Snack", self.fast)
        new = self.bank(self.kbank, date(2026, 5, 9), "-60", "PMT. PROMPTPAY mPhone")
        self.assertIsNone(self.like(new))

    def test_many_answers_are_all_shown_with_a_warning(self):
        text = "Transfer Withdrawal K PLUS To PromptPay X9015 SOMEONE+"
        for n, desc in enumerate(["Movement – From KBank to Krungsri"] * 3
                                 + ["Movimento – da KBank a Krungsri"] * 2
                                 + ["Giroconto da KBank a Krungsri", ""]):
            self.bank(self.kbank, date(2026, 4, 1 + n), "-50", text, desc, self.drinks)
        new = self.bank(self.kbank, date(2026, 5, 9), "-60", text)
        like = self.like(new)
        self.assertTrue(like.mixed)
        self.assertFalse(like.sure)
        self.assertEqual([(c.description, c.count) for c in like.choices],
                         [("Movement – From KBank to Krungsri", 3),
                          ("Movimento – da KBank a Krungsri", 2),
                          ("", 1), ("Giroconto da KBank a Krungsri", 1)])
        self.login()
        page = self.client.get(reverse("transaction_edit", args=[new.pk])).content.decode()
        self.assertIn("4 different answers before", page)
        self.assertIn('data-description="Giroconto da KBank a Krungsri"', page)
        self.assertIn("(no description)", page)
        review = self.client.get(reverse("review")).content.decode()
        self.assertIn("4 different answers before", review)
        self.assertIn(f'name="use_like" value="{new.pk}:3"', review)
        self.client.post(reverse("review"), {"use_like": f"{new.pk}:1"})
        new.refresh_from_db()
        self.assertEqual((new.category, new.description), (self.drinks, "Movimento – da KBank a Krungsri"))

    def test_up_to_three_answers_no_warning(self):
        text = "Transfer Withdrawal K PLUS To PromptPay X9015 SOMEONE+"
        self.bank(self.kbank, date(2026, 4, 1), "-50", text, "One way", self.drinks)
        self.bank(self.kbank, date(2026, 4, 2), "-50", text, "Another way", self.drinks)
        new = self.bank(self.kbank, date(2026, 5, 9), "-60", text)
        self.assertFalse(self.like(new).mixed)
        self.login()
        self.assertNotContains(self.client.get(reverse("transaction_edit", args=[new.pk])),
                               "different answers before")

    def test_a_categorised_movement_does_not_count_itself(self):
        a = self.bank(self.kbank, date(2026, 5, 1), "-5", "SHOP X1", "Shop", self.drinks)
        self.assertIsNone(self.like(a))                   # only itself
        b = self.bank(self.kbank, date(2026, 5, 2), "-5", "SHOP X1", "Shop", self.drinks)
        from django.core.cache import cache
        cache.clear()
        self.assertEqual(self.like(b).choices[0].count, 1)


class QuickAddPageTests(Base):
    def test_voice_row_has_clear_and_language(self):
        self.login()
        html = self.client.get(reverse("add")).content.decode()
        self.assertIn('id="say-clear"', html)
        self.assertIn('<option value="th-TH">TH</option>', html)
        self.assertIn("simple:", html)                       # the "read with simple rules" note


class BulkCategoryTests(Base):
    """Review: tick several movements, give them one category (December 2026:
    transfers filed as Food on the Thai banks)."""

    def setUp(self):
        super().setUp()
        from .models import Category
        food = Category.objects.create(name_en="Food")
        self.restaurants = Category.objects.create(name_en="Restaurants", parent=food)
        banks = Category.objects.create(name_en="Banks")
        self.own = Category.objects.create(name_en="Between own accounts", parent=banks,
                                           is_internal_transfer=True)
        self.a = tx(self.fineco, date(2026, 11, 1), "-100", "", bank_description="TRF TO SCB X9001",
                    category=self.restaurants)
        self.b = tx(self.fineco, date(2026, 11, 2), "-50", "My note", category=self.restaurants)
        self.c = tx(self.fineco, date(2026, 11, 3), "-20", "Lunch", category=self.restaurants)
        self.login()

    def post(self, picks, category, query=""):
        return self.client.post(reverse("review") + query, {
            "bulk_apply": "1", "pick": [t.pk for t in picks], "bulk_category": category})

    def test_ticked_ones_get_the_category(self):
        resp = self.client.get(reverse("review"))
        self.assertContains(resp, 'name="pick"', count=3)
        self.assertContains(resp, 'name="bulk_apply"')
        resp = self.post([self.a, self.b], self.own.pk, "?account=%d" % self.fineco.pk)
        self.assertRedirects(resp, reverse("review") + "?account=%d" % self.fineco.pk)
        for t in (self.a, self.b, self.c):
            t.refresh_from_db()
        self.assertEqual((self.a.category, self.b.category, self.c.category),
                         (self.own, self.own, self.restaurants))
        self.assertEqual(self.b.description, "My note")          # your text stays

    def test_only_rows_of_the_list_and_only_a_specific_category(self):
        self.post([self.a], self.own.parent.pk)                   # a general category: refused
        self.a.refresh_from_db()
        self.assertEqual(self.a.category, self.restaurants)
        # Filtered on another account: the Fineco row is not in the list, so it stays.
        self.post([self.a], self.own.pk, "?account=%d" % self.hers.pk)
        self.a.refresh_from_db()
        self.assertEqual(self.a.category, self.restaurants)

    def test_the_spending_follows(self):
        from . import reports
        self.post([self.a], self.own.pk)
        month = reports.summarize(self.me, date(2026, 11, 1), date(2026, 11, 30), "EUR",
                                  accounts=Account.objects.filter(pk=self.fineco.pk))
        self.assertEqual(month.spending, D("70"))


class EditInPanelTests(Base):
    """Edit opens in the pop-up panel of the list (in a frame): no menus, and
    Save or Delete answer with a small page that tells the list."""

    def setUp(self):
        super().setUp()
        self.login()
        self.t = tx(self.fineco, date(2026, 12, 1), "-20.27", "Charges")
        self.url = reverse("transaction_edit", args=[self.t.pk]) + "?next=/transactions/&panel=1"

    def test_panel_page_has_no_menus_and_may_be_framed(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp["X-Frame-Options"], "SAMEORIGIN")
        self.assertContains(resp, 'class="in-panel"')
        self.assertNotContains(resp, 'class="tabbar"')
        self.assertNotContains(resp, 'id="tx-panel"')
        # The normal page keeps them, and the details panel's Edit opens in the panel.
        self.assertContains(self.client.get(reverse("transaction_edit", args=[self.t.pk])), 'class="tabbar"')
        detail = self.client.get(reverse("transaction_detail", args=[self.t.pk]) + "?panel=1")
        self.assertContains(detail, 'class="btn tx-edit"')

    def test_save_and_delete_tell_the_list(self):
        resp = self.client.post(self.url, {
            "direction": "out", "amount_abs": "20.27", "date": "2026-12-01",
            "account": self.fineco.pk, "description": "Bank charges", "original_currency": "EUR",
            "note": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "txDone")
        self.t.refresh_from_db()
        self.assertEqual(self.t.description, "Bank charges")
        resp = self.client.post(self.url, {"delete": "1"})
        self.assertContains(resp, "txDone")
        self.assertFalse(type(self.t).objects.filter(pk=self.t.pk).exists())
        # Errors stay in the panel, with the form.
        t2 = tx(self.fineco, date(2026, 12, 2), "-5", "Coffee")
        url2 = reverse("transaction_edit", args=[t2.pk]) + "?panel=1"
        resp = self.client.post(url2, {"direction": "out", "amount_abs": "", "date": "2026-12-02",
                                       "account": self.fineco.pk, "original_currency": "EUR"})
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, 'class="in-panel"', status_code=400)


class SavedFilterTests(Base):
    """Transactions and Review keep the last filters used, and saved ones."""

    def setUp(self):
        super().setUp()
        self.login()
        tx(self.fineco, date(2026, 12, 1), "-20", "Coffee")

    def test_last_five_are_kept_newest_first(self):
        from .models import SavedFilter
        url = reverse("transactions")
        for n in range(7):
            self.client.get(url, {"q": f"coffee{n}", "account": self.fineco.pk})
        self.client.get(url, {"account": self.fineco.pk, "q": "coffee6"})   # same, other order
        self.client.get(url)                                                # no filters: kept as is
        recent = SavedFilter.objects.filter(user=self.me, page="transactions", name="")
        self.assertEqual([r.query for r in recent],
                         [f"account={self.fineco.pk}&q=coffee{n}" for n in (6, 5, 4, 3, 2)])
        page = self.client.get(url)
        self.assertContains(page, "Recent")
        self.assertContains(page, f'href="/transactions/?account={self.fineco.pk}&amp;q=coffee6"')
        self.assertContains(page, "“coffee6” · Fineco")
        # The list on now is not offered again; the other person has her own.
        page = self.client.get(url, {"q": "coffee6", "account": self.fineco.pk})
        self.assertNotContains(page, f'href="/transactions/?account={self.fineco.pk}&amp;q=coffee6"')
        self.assertFalse(SavedFilter.objects.filter(user=self.her).exists())

    def test_save_with_a_name_and_remove(self):
        from .models import SavedFilter
        query = f"account={self.fineco.pk}&type=out"
        resp = self.client.post(reverse("saved_filter"), {
            "page": "review", "query": query, "name": "Fineco expenses", "action": "save"})
        self.assertRedirects(resp, "/review/?" + query, fetch_redirect_response=False)
        page = self.client.get(reverse("review"))
        self.assertContains(page, "Fineco expenses")
        row = SavedFilter.objects.get(name="Fineco expenses")
        self.assertEqual((row.page, row.query, row.user), ("review", query, self.me))
        # Not on the other list; nobody else can remove it.
        self.assertNotContains(self.client.get(reverse("transactions")), "Fineco expenses")
        self.client.force_login(self.her)
        self.client.post(reverse("saved_filter"), {"page": "review", "id": row.pk, "action": "delete"})
        self.assertTrue(SavedFilter.objects.filter(pk=row.pk).exists())
        self.login()
        self.client.post(reverse("saved_filter"), {"page": "review", "id": row.pk, "action": "delete"})
        self.assertFalse(SavedFilter.objects.filter(pk=row.pk).exists())
        resp = self.client.post(reverse("saved_filter"), {"page": "elsewhere", "query": query,
                                                          "name": "x", "action": "save"})
        self.assertEqual(resp.status_code, 404)
