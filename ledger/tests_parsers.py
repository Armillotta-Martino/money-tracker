"""Parser tests with small Excel files built in memory (no real bank data).
"""

import glob
import io
import os
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from unittest import skipUnless

import openpyxl
from django.test import SimpleTestCase

from .importers import ParseError, detect_format, hype, thai_pdf, thai_xlsx
from .importers.base import parse_number


def xlsx(*sheets):
    """Build an .xlsx in memory; each sheet is a list of rows."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for i, rows in enumerate(sheets, start=1):
        ws = wb.create_sheet(f"Table {i}")
        for row in rows:
            ws.append(list(row))
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


BBL_HEADER = ("วันที่ Date", "รายการ Particulars", "เลขที่เช็ค Chq.No.", "ถอน Withdrawal",
              "ฝาก Deposit", "คงเหลือ Balance", "ผานทาง Via")


class ParseNumberTests(SimpleTestCase):
    def test_styles(self):
        self.assertEqual(parse_number(17086.32), D("17086.32"))
        self.assertEqual(parse_number("12,203.32   mPhone"), D("12203.32"))
        self.assertEqual(parse_number("8.063,48"), D("8063.48"))
        self.assertEqual(parse_number("157"), D("157.00"))
        self.assertEqual(parse_number("--51.68   mPhone"), D("-51.68"))
        self.assertIsNone(parse_number(""))
        self.assertIsNone(parse_number("mPhone"))


class BangkokBankTests(SimpleTestCase):
    def test_signs_come_from_the_balance(self):
        f = xlsx(
            [BBL_HEADER,
             (datetime(2025, 7, 1), "B/F", None, None, None, 16586.32, None),
             (datetime(2025, 7, 1), "TRF FR OTH BK", None, None, 500.0, 17086.32, "mPhone"),
             (datetime(2025, 7, 1), "TRF TO OTH BK", None, 259.0, None, 16827.32, "mPhone")],
            # Second page: different columns and balance stuck to the channel.
            [BBL_HEADER[:4] + (None, None) + BBL_HEADER[4:],
             (datetime(2025, 7, 20), "PMT. PROMPTPAY", None, 27.0, None, None, None,
              "16,800.32   mPhone", None)],
        )
        st = thai_xlsx.parse_bbl_xlsx(f)
        self.assertEqual([l.amount for l in st.lines], [D("500"), D("-259"), D("-27")])
        self.assertEqual(st.opening_balance, D("16586.32"))
        self.assertEqual(st.closing_balance, D("16800.32"))
        self.assertEqual(st.check_balances(), 0)

    def test_overdraft_and_backdated_debit_are_accepted(self):
        f = xlsx([BBL_HEADER,
                  (datetime(2025, 9, 1), "B/F", None, None, None, 20.0, None),
                  (datetime(2025, 9, 2), "TRF. PROMPTPAY", None, 30.0, None, "--10.00   mPhone", None),
                  (datetime(2025, 9, 1), "AUTO DEBIT", None, 50.0, None, "--60.00   Auto", None)])
        st = thai_xlsx.parse_bbl_xlsx(f)
        self.assertEqual(st.closing_balance, D("-60.00"))

    def test_swapped_dates_are_refused(self):
        f = xlsx([BBL_HEADER,
                  (datetime(2025, 9, 1), "B/F", None, None, None, 100.0, None),
                  (datetime(2025, 9, 20), "PMT", None, 10.0, None, 90.0, None),
                  (datetime(2025, 3, 21), "PMT", None, 10.0, None, 80.0, None)])
        with self.assertRaisesRegex(ParseError, "swapped"):
            thai_xlsx.parse_bbl_xlsx(f)

    def test_amount_that_does_not_match_the_balance_is_refused(self):
        f = xlsx([BBL_HEADER,
                  (datetime(2025, 9, 1), "B/F", None, None, None, 100.0, None),
                  (datetime(2025, 9, 2), "PMT", None, 15.0, None, 90.0, None)])
        with self.assertRaisesRegex(ParseError, "balance changes by"):
            thai_xlsx.parse_bbl_xlsx(f)

    def test_bank_totals_must_match(self):
        footer = ("Total No. of Debits", None, None, None, "1\n0",
                  "Total Debit Amount\nTotal Credit Amount", None, "99.00\n0.00")
        f = xlsx([BBL_HEADER,
                  (datetime(2025, 9, 1), "B/F", None, None, None, 100.0, None),
                  (datetime(2025, 9, 2), "PMT", None, 10.0, None, 90.0, None),
                  footer])
        with self.assertRaisesRegex(ParseError, "total money out is 99.00"):
            thai_xlsx.parse_bbl_xlsx(f)


KBANK_HEADER = ("Date", "Time/\nEff.Date", "Descriptions", "Withdrawal / Deposit",
                "Outstanding Balance\n(THB)", "Channel", "Details")


class KBankTests(SimpleTestCase):
    def build(self, ending="8385.00"):
        return xlsx(
            [("Account Number", "987-6-54321-0"), ("Period", "01/09/2025 - 24/10/2025"),
             (f"Ending Balance          {ending}", None)],
            [KBANK_HEADER,
             (datetime(2025, 9, 1), None, "Beginning Balance", None, 0.0, None, None),
             (datetime(2025, 9, 28), "17:23", "Open Account", None, 0.0, "Branch", "Ref"),
             (datetime(2025, 10, 4), "23:20", "QR Transfer Deposit", 9000.0, 9000.0, "MYQR", "Ref KPP"),
             (datetime(2025, 10, 5), "19:40", "Payment", 615.0, 8385.0, "K PLUS",
              "Paid for Ref X0743 MR.D.I.Y.(BANGKOK)"),
             (None, None, None, None, None, None, "COMPANY LIMITED.")],
        )

    def test_statement(self):
        st = thai_xlsx.parse_kbank_xlsx(self.build())
        self.assertEqual(st.account_ref, "9876543210")
        self.assertEqual((st.period_start, st.period_end), (date(2025, 9, 1), date(2025, 10, 24)))
        self.assertEqual([l.amount for l in st.lines], [D("9000"), D("-615")])
        self.assertIn("COMPANY LIMITED.", st.lines[1].description)   # continuation row joined
        self.assertEqual(st.closing_balance, D("8385.00"))

    def test_ending_balance_printed_by_the_bank_must_match(self):
        with self.assertRaisesRegex(ParseError, "ending balance"):
            thai_xlsx.parse_kbank_xlsx(self.build(ending="1.00"))


HYPE_HEADER = ("Data operazione", "Data contabile", "Iban", "Tipologia", "Nome",
               "Descrizione", "Importo ( € )")


class HypeTests(SimpleTestCase):
    def test_movements(self):
        recent = (date.today() - timedelta(days=1)).strftime("%d/%m/%Y")
        f = xlsx([HYPE_HEADER,
                  (recent, "", "IT00X0000", "Pagamento", "Shop", "SHOP Bangkok", -9.99),
                  ("29/12/2024", "29/12/2024", "IT00X0000", "Rimborso", "Rimborso",
                   "SHOPEE BANGKOK Transazione originale: THB 1515,00", 44.26),
                  ("25/12/2024", "28/12/2024", "IT00X0000", "Pagamento", "Shopee",
                   "SHOPEE*(FOR SHOPEE) BANGKOK", -42.26),
                  ("15/10/2019", "", "IT00X0000", "Pagamento", "Old", "OLD CARD PAYMENT", -1.87)])
        st = hype.parse_xlsx(f)
        # Oldest first; the recent movement without booking date is pending.
        self.assertEqual([l.amount for l in st.lines], [D("-1.87"), D("-42.26"), D("44.26")])
        self.assertEqual(st.lines[0].date, date(2019, 10, 15))        # old, no booking date
        self.assertEqual(st.lines[1].date, date(2024, 12, 28))        # booking date
        self.assertEqual(st.lines[1].value_date, date(2024, 12, 25))  # operation date
        self.assertEqual(st.lines[2].original_currency, "THB")
        self.assertEqual(st.lines[2].original_amount, D("1515.00"))
        self.assertEqual(st.account_ref, "IT00X0000")
        self.assertEqual(len(st.notes), 1)
        self.assertIsNone(st.check_balances())

    def test_other_files_are_refused(self):
        with self.assertRaises(ParseError):
            hype.parse_xlsx(xlsx([("Date", "Amount"), ("01/01/2025", 1)]))
