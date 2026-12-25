"""Bank documents on the Review page: upload, open, delete, guessing the
type and period from the file name, and the folder loader."""

import glob
import os
import re
import shutil
import tempfile
from unittest import skipUnless
from datetime import date
from decimal import Decimal as D
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from . import documents
from .models import BankDocument
from .tests_pages import Base

MEDIA = tempfile.mkdtemp()


class GuessTests(SimpleTestCase):
    def test_names_from_the_banks(self):
        S, M = BankDocument.STATEMENT, BankDocument.MOVEMENTS
        cases = {
            "2019 Q1.pdf": (S, date(2019, 1, 1), date(2019, 3, 31)),
            "2024 Q4.pdf": (S, date(2024, 10, 1), date(2024, 12, 31)),
            "Estratto conto 2023.pdf": (S, date(2023, 1, 1), date(2023, 12, 31)),
            "Lista movimenti 01 Gen 2018 - 31 Dic 2018.xlsx": (M, date(2018, 1, 1), date(2018, 12, 31)),
            "Lista movimenti 01 Gen 2026 - 20 Set 2026.xlsx": (M, date(2026, 1, 1), date(2026, 9, 20)),
            "Lista movimenti 01 Gen 2026 - 01 Dic 2026.csv": (M, date(2026, 1, 1), date(2026, 12, 1)),
            "Transaction export 20 Luglio - 30 Novembre.csv": (M, None, None),
            "photo.jpg": (BankDocument.OTHER, None, None),
        }
        for name, want in cases.items():
            self.assertEqual(documents.guess(name), want, name)


@override_settings(MEDIA_ROOT=MEDIA)
class DocumentPageTests(Base):
    def upload(self, *files, account=None, kind=""):
        return self.client.post(reverse("document_upload"), {
            "account": (account or self.fineco).pk, "kind": kind,
            "files": [SimpleUploadedFile(n, body) for n, body in files]})

    def test_add_open_and_delete(self):
        self.login()
        resp = self.upload(("2019 Q1.pdf", b"%PDF-1.4 one"),
                           ("Lista movimenti 01 Gen 2019 - 31 Dic 2019.xlsx", b"xlsx"))
        self.assertRedirects(resp, reverse("review") + "#documents", fetch_redirect_response=False)
        self.assertEqual(BankDocument.objects.count(), 2)
        pdf = BankDocument.objects.get(filename="2019 Q1.pdf")
        self.assertEqual((pdf.kind, pdf.period_end), (BankDocument.STATEMENT, date(2019, 3, 31)))

        html = self.client.get(reverse("review")).content.decode()
        self.assertIn('id="documents"', html)
        self.assertIn("2019 Q1.pdf", html)
        self.assertIn("date_from=2019-01-01&amp;date_to=2019-03-31", html)   # its movements

        resp = self.client.get(reverse("document_open", args=[pdf.pk]))
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertIn("inline", resp["Content-Disposition"])
        self.assertEqual(b"".join(resp.streaming_content), b"%PDF-1.4 one")
        xlsx = BankDocument.objects.exclude(pk=pdf.pk).get()
        self.assertIn("attachment", self.client.get(
            reverse("document_open", args=[xlsx.pk]))["Content-Disposition"])

        path = Path(pdf.file.path)
        self.client.post(reverse("document_delete", args=[pdf.pk]))
        self.assertFalse(BankDocument.objects.filter(pk=pdf.pk).exists())
        self.assertFalse(path.exists())                                   # file gone too

    def test_same_file_twice_and_bad_type(self):
        self.login()
        self.upload(("a.pdf", b"same"))
        self.upload(("copy.pdf", b"same"), ("run.exe", b"MZ"), kind=BankDocument.OTHER)
        self.assertEqual(list(BankDocument.objects.values_list("filename", flat=True)), ["a.pdf"])

    def test_chosen_type_wins(self):
        self.login()
        self.upload(("notes.pdf", b"x"), kind=BankDocument.OTHER)
        self.assertEqual(BankDocument.objects.get().kind, BankDocument.OTHER)

    def test_only_the_admin_and_never_hidden_accounts_of_others(self):
        self.login()
        self.upload(("mine.pdf", b"x"))
        doc = BankDocument.objects.get()
        self.login("partner")
        self.assertEqual(self.client.get(reverse("document_open", args=[doc.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("document_delete", args=[doc.pk])).status_code, 404)
        self.assertEqual(self.upload(("x.pdf", b"y"), account=self.hers).status_code, 404)
        self.assertEqual(BankDocument.objects.count(), 1)

    def test_load_a_folder(self):
        root = Path(tempfile.mkdtemp())
        try:
            (root / "Fineco").mkdir()
            (root / "Fineco" / "2020 Q2.pdf").write_bytes(b"pdf")
            (root / "Nobody").mkdir()
            (root / "Nobody" / "x.pdf").write_bytes(b"pdf")
            call_command("load_documents", str(root), stdout=open(root / "out.txt", "w"))
            call_command("load_documents", str(root), stdout=open(root / "out.txt", "w"))
        finally:
            shutil.rmtree(root)
        doc = BankDocument.objects.get()
        self.assertEqual((doc.account, doc.period_start), (self.fineco, date(2020, 4, 1)))


HYPE_CSV = (
    "Data operazione,Data contabile,Iban,Tipologia,Nome,Descrizione,Importo ( € )\n"
    "11/05/2025,14/05/2025,IT00X0000000000000000999999,Pagamento,Shop,SHOP ROME,-17.52\n"
    "05/05/2025,07/05/2025,IT00X0000000000000000999999,Pagamento,Grab,GRAB BANGKOK,-3.9\n"
    "01/05/2025,01/05/2025,IT00X0000000000000000999999,Pagamento,Fee,CANONE 04/2025,-1.0\n"
    "02/05/2025,02/05/2025,IT00X0000000000000000999999,Ricarica,Top up,RICARICA,150.0\n"
)


class HypeCsvTests(SimpleTestCase):
    def test_reads_plain_dot_amounts(self):
        import io

        from .importers import PARSERS, detect_format
        f = io.BytesIO(("﻿" + HYPE_CSV).encode("utf-8"))
        self.assertEqual(detect_format(f), "hype_csv")
        st = PARSERS["hype_csv"](f)
        self.assertEqual([str(l.amount) for l in st.lines], ["-1.00", "150.00", "-3.90", "-17.52"])
        self.assertEqual((st.lines[-1].date, st.lines[-1].value_date), (date(2025, 5, 14), date(2025, 5, 11)))
        self.assertEqual(st.account_ref, "IT00X0000000000000000999999")

    def test_semicolon_and_italian_decimals(self):
        import io

        from .importers import PARSERS
        text = HYPE_CSV.replace(",", ";").replace("-17.52", "-1.017,52")
        st = PARSERS["hype_csv"](io.BytesIO(text.encode("utf-8")))
        self.assertIn("-1017.52", [str(l.amount) for l in st.lines])


@override_settings(MEDIA_ROOT=MEDIA)
class DocumentCheckTests(Base):
    def setUp(self):
        super().setUp()
        from .tests_pages import tx
        self.hype = self.fineco          # any EUR account of mine
        self.hype.bank_ref = "IT00X0000000000000000999999"
        self.hype.save()
        tx(self.hype, date(2025, 5, 11), "-17.52", "Shop")           # on the operation date
        tx(self.hype, date(2025, 5, 1), "-1", "Fee")
        tx(self.hype, date(2025, 5, 2), "160", "Top up")             # other amount
        tx(self.hype, date(2025, 5, 4), "-20", "Cash")               # not in the file
        tx(self.hype, date(2025, 6, 30), "-5", "Later")              # after the file: not counted
        self.login()
        self.client.post(reverse("document_upload"), {
            "account": self.hype.pk, "kind": "",
            "files": [SimpleUploadedFile("Lista movimenti 01 Gen 2025 - 31 Dic 2025.csv",
                                         HYPE_CSV.encode("utf-8"))]})
        self.doc = BankDocument.objects.get()

    def review(self, **extra):
        return self.client.get(reverse("review"), {"doc": self.doc.pk, **extra})

    def test_review_shows_only_the_document_rows_marked(self):
        from .models import Transaction
        before = Transaction.objects.count()
        resp = self.review()
        rows = {t.description: t.in_file for t in resp.context["page"]}
        self.assertEqual(rows, {"Shop": "yes", "Fee": "yes", "Top up": "diff", "Cash": "no"})
        info = resp.context["doc_info"]
        self.assertEqual((info["found"], info["to_confirm"]), (2, 2))
        self.assertEqual([str(m["amount"]) for m in info["missing"]], ["-3.90"])
        self.assertEqual(Transaction.objects.count(), before)          # read-only
        html = resp.content.decode()
        self.assertIn("Confirm the 2 movements found in the file", html)
        self.assertIn("not in the file", html)
        self.assertIn("1 missing · 1 extra", self.client.get(reverse("review")).content.decode())

    def test_confirm_only_the_rows_in_the_file(self):
        from .models import Transaction
        resp = self.client.post(reverse("review") + f"?doc={self.doc.pk}", {"confirm_doc": "1"})
        self.assertRedirects(resp, reverse("review") + f"?doc={self.doc.pk}",
                             fetch_redirect_response=False)
        confirmed = set(Transaction.objects.filter(confirmed=True).values_list("description", flat=True))
        self.assertEqual(confirmed, {"Shop", "Fee"})
        self.assertNotIn("Confirm the", self.review().content.decode().split("doc-review")[1][:3000])

    def test_check_again_after_a_fix(self):
        from .models import Transaction
        Transaction.objects.filter(description="Top up").update(amount=150, original_amount=150)
        self.review()                                                  # first check, then
        self.assertRedirects(self.client.get(reverse("document_check", args=[self.doc.pk])),
                             reverse("review") + f"?doc={self.doc.pk}", fetch_redirect_response=False)
        rows = {t.description: t.in_file for t in self.review().context["page"]}
        self.assertEqual(rows["Top up"], "yes")

    def test_file_of_another_account(self):
        Account = type(self.fineco)
        other = Account.objects.create(name="Other", currency="EUR", owner=self.me,
                                       bank_ref="IT11")
        self.doc.account = other
        self.doc.save()
        c = self.review().context["doc_info"]["check"]
        self.assertEqual((c["other_account"], c["other_account_name"]),
                         ("IT00X0000000000000000999999", "Fineco"))
        self.assertNotIn("found in the file</button>", self.review().content.decode())
        self.client.post(reverse("review") + f"?doc={self.doc.pk}", {"confirm_doc": "1"})
        from .models import Transaction
        self.assertFalse(Transaction.objects.filter(confirmed=True).exists())

    def test_unknown_format_is_said_plainly(self):
        self.client.post(reverse("document_upload"), {
            "account": self.fineco.pk, "kind": "movements",
            "files": [SimpleUploadedFile("export.csv", b"a,b,c\n1,2,3\n")]})
        doc = BankDocument.objects.get(filename="export.csv")
        resp = self.client.get(reverse("review"), {"doc": doc.pk})
        self.assertEqual(resp.context["doc_info"], {"ok": False, "reason": "format"})
        self.assertEqual(len(resp.context["page"].object_list), 0)

    def test_send_to_import_preview(self):
        from .models import ImportBatch
        resp = self.client.post(reverse("document_import", args=[self.doc.pk]))
        batch = ImportBatch.objects.get()
        self.assertRedirects(resp, reverse("import_detail", args=[batch.pk]),
                             fetch_redirect_response=False)
        self.assertEqual(batch.status, ImportBatch.PREVIEW)
        self.assertEqual(batch.parser, "hype_csv")

    def test_partner_cannot_check(self):
        self.login("partner")
        self.assertEqual(self.client.get(reverse("document_check", args=[self.doc.pk])).status_code, 404)
        self.assertEqual(self.review().status_code, 404)

    def test_reviewed_flag_when_every_row_is_confirmed(self):
        from .models import Transaction
        self.review()                                                   # checks the file
        html = self.client.get(reverse("review")).content.decode()
        self.assertIn("0/4 confirmed", html)
        self.client.post(reverse("review") + f"?doc={self.doc.pk}", {"confirm_doc": "1"})
        self.assertIn("2/4 confirmed", self.client.get(reverse("review")).content.decode())
        resp = self.review()
        self.assertEqual(resp.context["doc_info"]["open"], 2)          # ≠ and ✗ left to check
        Transaction.objects.filter(description__in=["Top up", "Cash"]).update(confirmed=True)
        html = self.client.get(reverse("review")).content.decode()
        self.assertIn("☑ reviewed", html)
        self.assertNotIn("/4 confirmed", html)
        self.assertIn("Reviewed: every movement of this file is confirmed.",
                      self.review().content.decode())

    def test_previous_iban_still_belongs_to_the_account(self):
        from .models import ImportBatch
        self.hype.bank_ref = "IT99 Z111 1111 1111 1111 1999 999"           # the new IBAN
        self.hype.old_refs = "IT11X0000000000000000111111, IT00 X000 0000 0000 0000 0999 999"
        self.hype.save()
        self.client.get(reverse("document_check", args=[self.doc.pk]))
        info = self.review().context["doc_info"]
        self.assertEqual(info["check"]["other_account"], "")
        self.assertEqual(info["to_confirm"], 2)
        self.client.post(reverse("document_import", args=[self.doc.pk]))
        self.assertEqual(ImportBatch.objects.get().account, self.hype)    # not refused
        self.hype.old_refs = ""
        self.hype.save()
        self.client.get(reverse("document_check", args=[self.doc.pk]))
        self.assertTrue(self.review().context["doc_info"]["check"]["other_account"])


HYPE_PDF_TEXT = """ESTRATTO CONTO HYPE 2025
Conto n. EM000999999
IBAN: IT00X0000000000000000999999
RIEPILOGO OPERAZIONI
Saldo contabile al 31/12/2024 100,00
Data Data Valuta Tasso di
Importo in Euro Descrizione Divisa Importo in Divisa
Operazione Addebito Cambio
29/12/2024 01/01/2025 -2,51 XDT*BOLT SUPPORT SERVI BANGKOK
TRANSAZIONE ORIGINALE: THB 86,00
01/01/2025 01/01/2025 -1,00 CANONE HYPE PLUS 12/2024
HYPES.p.A.-SedeLegale:P.zzaG.Sella,1-13900Biella(BI)
Pagina 1 di 2
ESTRATTO CONTO HYPE 2025
Data Data Valuta Tasso di
Operazione Addebito Cambio
05/02/2025 05/02/2025 1.050,00 RICARICA HYPE
Saldo contabile al 31/12/2025 1.146,49
Giacenza media ai fini ISEE per il periodo 01/01/2025 - 31/12/2025
"""

TR_CSV = (
    '"datetime","date","account_type","category","type","asset_class","name","symbol","shares",'
    '"price","amount","fee","tax","currency","original_amount","original_currency","fx_rate",'
    '"description","transaction_id","counterparty_name","counterparty_iban","payment_reference","mcc_code"\n'
    '"2026-08-23T15:25:30Z","2026-08-23","DEFAULT","CASH","CARD_TRANSACTION_INTERNATIONAL","","DREAMHOST",'
    '"","","","-20.900000","","","EUR","-24.39","USD","0.85","DREAMHOST, 24,39 $","id1","","","","4816"\n'
    '"2026-09-01T12:17:11Z","2026-09-01","DEFAULT","CASH","INTEREST_PAYMENT","","","","","","3.600000",'
    '"","-0.93","EUR","","","","Interest payment","id2","","","",""\n'
    '"2026-09-02T12:17:11Z","2026-09-02","DEFAULT","CASH","TRANSFER_INBOUND","","ME","","","","1000.000000",'
    '"","","EUR","","","","","id3","ME","IT11","",""\n'
)


class MoreParserTests(SimpleTestCase):
    def test_hype_statement_pdf_text(self):
        from .importers import hype_pdf
        st = hype_pdf.parse_text(HYPE_PDF_TEXT)
        self.assertEqual((st.opening_balance, st.closing_balance), (D("100.00"), D("1146.49")))
        self.assertEqual((st.period_start, st.period_end), (date(2025, 1, 1), date(2025, 12, 31)))
        self.assertEqual(st.account_ref, "IT00X0000000000000000999999")
        self.assertEqual([str(l.amount) for l in st.lines], ["-2.51", "-1.00", "1050.00"])
        bolt = st.lines[0]
        self.assertEqual((bolt.date, bolt.value_date), (date(2025, 1, 1), date(2024, 12, 29)))
        self.assertEqual((bolt.original_currency, str(bolt.original_amount)), ("THB", "-86.00"))
        self.assertNotIn("HYPES", " ".join(l.description for l in st.lines))
        self.assertEqual(st.check_balances(), D("0"))

    def test_trade_republic_csv(self):
        import io

        from .importers import PARSERS, detect_format
        f = io.BytesIO(TR_CSV.encode("utf-8"))
        self.assertEqual(detect_format(f), "trade_republic_csv")
        st = PARSERS["trade_republic_csv"](f)
        self.assertEqual([str(l.amount) for l in st.lines], ["-20.90", "2.67", "1000.00"])
        self.assertEqual((st.lines[0].original_currency, str(st.lines[0].original_amount)),
                         ("USD", "-24.39"))
        self.assertEqual(st.lines[2].description, "Incoming transfer ME")
        self.assertEqual(st.currency, "EUR")


MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


class KbankFooterTests(SimpleTestCase):
    def test_a_line_with_just_a_bracket_is_not_the_footer(self):
        from .importers.thai_pdf import KBANK_FOOTER
        self.assertIsNone(KBANK_FOOTER.match(")"))
        self.assertTrue(KBANK_FOOTER.match(")52-30("))
        self.assertTrue(KBANK_FOOTER.search("11-22-3.V-AB_CD-100MF-FDPBK"))
