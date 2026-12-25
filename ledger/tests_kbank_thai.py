"""KBank statements in Thai: same table as the English ones, Thai labels.
Made-up numbers and names only."""

from contextlib import contextmanager
from datetime import date, time
from decimal import Decimal as D
from unittest import mock

from django.test import SimpleTestCase

from .importers import thai_pdf
from .models import Account

PAGE = """หน้าที่ (PAGE/OF) 1/1
ชื่อบัญชี น.ส. ทดสอบ ทดสอบ เลขที่อ้างอิง 1
เลขที่บัญชีเงินฝาก 123-4-56789-0
รอบระหว่างวันที่ 01/05/2026 - 31/05/2026
ยอดยกไป 1,850.00
1/1(0001)
รวมถอนเงิน 2 รายการ 450.00
รวมฝากเงิน 1 รายการ 1,000.00
เวลา/ ยอดคงเหลือ
วันที่ รายการ ถอนเงิน / ฝากเงิน ช่องทาง รายละเอียด
วันที่มีผล (บาท)
01-05-26 ยอดยกมา 1,300.00
06-05-26 20:42 โอนเงิน 250.00 1,050.00 K PLUS โอนไป X1234 ร้านทดสอบ
07-05-26 18:00 รับโอนเงิน 1,000.00 2,050.00 ต่างธนาคาร จาก X5678 TEST SHOP+
08-05-26 16:09 ชำระเงิน 200.00 1,850.00 K PLUS เพื่อชำระ Ref X0001 TEST
COMPANY LIMITED
)52-30(
FDPBK
ออกโดย K PLUS"""

OLD_HEADER = PAGE.replace("เลขที่บัญชีเงินฝาก 123-4-56789-0", "เลขที่บัญชีเงินฝาก XXX-X-XX789-0")


@contextmanager
def fake_pdf(text):
    page = mock.Mock()
    page.extract_text.return_value = text
    yield mock.Mock(pages=[page])


class KBankThaiTests(SimpleTestCase):
    def parse(self, text=PAGE):
        with mock.patch.object(thai_pdf, "open_pdf", lambda f, p=None: fake_pdf(text)):
            return thai_pdf.parse_kbank_pdf(None)

    def test_thai_statement(self):
        st = self.parse()
        self.assertEqual(st.account_ref, "1234567890")
        self.assertEqual((st.period_start, st.period_end), (date(2026, 5, 1), date(2026, 5, 31)))
        self.assertEqual((st.opening_balance, st.closing_balance), (D("1300.00"), D("1850.00")))
        self.assertEqual([l.amount for l in st.lines], [D("-250"), D("1000"), D("-200")])
        self.assertEqual([l.time for l in st.lines], [time(20, 42), time(18, 0), time(16, 9)])
        self.assertIn("COMPANY LIMITED", st.lines[2].description)      # wrapped line joined

    def test_bank_totals_are_checked(self):
        with self.assertRaisesRegex(Exception, "total money out"):
            self.parse(PAGE.replace("รวมถอนเงิน 2 รายการ 450.00", "รวมถอนเงิน 2 รายการ 999.00"))

    def test_masked_account_number_of_old_statements(self):
        st = self.parse(OLD_HEADER)
        self.assertEqual(st.account_ref, "XXX-X-XX789-0".replace("-", ""))
        self.assertTrue(Account(bank_ref="123-4-56789-0").matches_ref(st.account_ref))
        self.assertFalse(Account(bank_ref="123-4-56123-0").matches_ref(st.account_ref))
        self.assertFalse(Account(bank_ref="99123-4-56789-0").matches_ref(st.account_ref))  # other length
