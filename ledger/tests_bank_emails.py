"""Bank emails: scripts/read_bank_emails.py reads the payment emails of a
mailbox; bank_emails.apply fills in payee and time of the movements they
match. Made-up accounts, names and amounts."""
import json
import mailbox
import os
import sys
import tempfile
from datetime import date, time
from decimal import Decimal as D
from email.message import EmailMessage
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from . import bank_emails, suggest
from .models import Account, Category, Transaction

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import read_bank_emails  # noqa: E402

User = get_user_model()

BBL_PAYMENT = """ยืนยันการชำระเงิน / Payments confirmation
บริการอัตโนมัติ: ยืนยันการจ่ายเงิน ผ่านโมบายแบงก์กิ้งธนาคารกรุงเทพ
ไปที่:
รหัสบริษัท / รหัสผู้ให้บริการ
010000000000001
ชื่อบริษัท / ชื่อผู้ให้บริการ
NOODLE SHOP TEST
จาก:
เลขที่บัญชี / หมายเลขบัตรเครดิต
006-1-xxx567
จำนวนเงิน (บาท)
40.00
ค่าธรรมเนียม (บาท)
0.00
วันที่
25 ตุลาคม 2569 เวลา 07:53:15 น.
"""
BBL_ALERT = """บริการแจ้งเตือน: รายการถอน/โอน/จ่ายเงินจากบัญชี
ถอน/โอน/จ่ายเงิน จากบัญชี : 006-1-xxx567
ยอดเงิน (บาท) : 40.00
รายการ ณ วันที่ : 25 ตุลาคม 2569 เวลา 07:53 น.
"""
KBANK_TRANSFER = """เรียน ผู้ใช้โทรศัพท์มือถือหมายเลข 06-XXXX-0000
วันที่ทำรายการ: 11/12/2026 23:29:18
โอนเงินจากบัญชี: xxx-x-x1234-x
ธนาคารผู้รับเงิน: ธนาคารกสิกรไทย
เพื่อเข้าบัญชี: 000-0-00000-0
ชื่อบัญชี: นาง ทดสอบ ตัวอย่าง
จำนวนเงิน (บาท): 1,500.00
"""


def mbox_with(*emails):
    path = os.path.join(tempfile.mkdtemp(), "mail.mbox")
    box = mailbox.mbox(path)
    for sender, subject, text in emails:
        m = EmailMessage()
        m["From"], m["Subject"] = sender, subject
        m.set_content(text)
        box.add(m)
    box.flush()
    box.close()
    return path


class ScriptTests(TestCase):
    def test_reads_payments_and_leaves_the_rest(self):
        path = mbox_with(
            ("Bangkok Bank <alert@bangkokbank.com>", "ยืนยันการชำระเงิน / Payments confirmation (25/10/2026 @ 07:53:15)", BBL_PAYMENT),
            ("Bangkok Bank <alert@bangkokbank.com>", "บริการแจ้งเตือนรายการถอน/โอน/จ่ายเงินจากบัญชี / Withdraw/Transfer/Payment Notification", BBL_ALERT),
            ("KBank <kplus@kasikornbank.com>", "Result of Funds Transfer (Success)", KBANK_TRANSFER),
            ("A friend <friend@example.com>", "Dinner on Friday?", "See you at 8"),
        )
        rows = read_bank_emails.read(path)
        self.assertEqual(len(rows), 3)
        pay = next(r for r in rows if r["kind"] == "payment")
        self.assertEqual((pay["account"], pay["date"], pay["time"], pay["amount"], pay["payee"]),
                         ("006-1-xxx567", "2026-10-25", "07:53:15", "-40.00", "NOODLE SHOP TEST"))
        alert = next(r for r in rows if r["kind"] == "alert")
        self.assertEqual((alert["amount"], alert["time"], alert["payee"]), ("-40.00", "07:53", ""))
        k = next(r for r in rows if r["bank"] == "kbank")
        self.assertEqual((k["account"], k["date"], k["time"], k["amount"], k["payee"]),
                         ("xxx-x-x1234-x", "2026-12-11", "23:29:18", "-1500.00", "นาง ทดสอบ ตัวอย่าง"))


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ApplyTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.bbl = Account.objects.create(name="Bangkok Bank", currency="THB", owner=self.me,
                                          bank_ref="0061234567")
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.me,
                                            bank_ref="9998812345")
        self.client.login(username="alex", password="pw-test-123456")

    def tx(self, account, day, amount, bank="PMT. PROMPTPAY mPhone", at=None, **kw):
        return Transaction.objects.create(account=account, date=day, amount=D(amount), time=at,
                                          original_amount=D(amount), original_currency="THB", created_by=self.me,
                                          bank_description=bank, description=bank, **kw)

    def email(self, account, day, amount, payee="", at=None, kind="payment"):
        return bank_emails.Email(bank="bbl", account=account, day=day, at=at, amount=D(amount),
                                 payee=payee, kind=kind)

    def test_masked_numbers_find_the_account(self):
        accounts = [self.bbl, self.kbank]
        self.assertEqual(bank_emails.account_for(accounts, "006-1-xxx567"), self.bbl)
        self.assertEqual(bank_emails.account_for(accounts, "xxx-x-x1234-x"), self.kbank)
        self.assertIsNone(bank_emails.account_for(accounts, "xxx-x-x7777-x"))

    def test_fills_payee_and_time_and_nothing_else(self):
        food = Category.objects.create(name_en="Food")
        a = self.tx(self.bbl, date(2026, 10, 25), "-40", category=food)
        b = self.tx(self.bbl, date(2026, 10, 25), "-60")
        result = bank_emails.apply([self.bbl], [
            self.email("006-1-xxx567", date(2026, 10, 25), "-40", "NOODLE SHOP TEST", time(7, 53, 15)),
            self.email("006-1-xxx567", date(2026, 10, 25), "-40", "", time(7, 53), kind="alert"),  # same payment
            self.email("006-1-xxx567", date(2026, 10, 26), "-99", "NOT IN THE APP"),
            self.email("xxx-x-x0000-x", date(2026, 10, 25), "-60", "OTHER ACCOUNT"),
        ])
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.payee, a.time, a.category, a.amount, a.date),
                         ("NOODLE SHOP TEST", time(7, 53, 15), food, D("-40"), date(2026, 10, 25)))
        self.assertEqual((b.payee, b.time), ("", None))
        self.assertEqual((result.matched, result.payees, result.times), (1, 1, 1))
        self.assertEqual([e.payee for _a, e in result.unmatched], ["NOT IN THE APP"])
        self.assertEqual(dict(result.other_accounts), {"xxx-x-x0000-x": 1})
        again = bank_emails.apply([self.bbl], [
            self.email("006-1-xxx567", date(2026, 10, 25), "-40", "NOODLE SHOP TEST", time(7, 53, 15))])
        self.assertEqual((again.matched, again.payees, again.times), (1, 0, 0))   # nothing new

    def test_the_time_tells_two_equal_payments_apart(self):
        early = self.tx(self.kbank, date(2026, 12, 11), "-50", bank="Transfer Withdrawal K PLUS", at=time(9, 0))
        late = self.tx(self.kbank, date(2026, 12, 11), "-50", bank="Transfer Withdrawal K PLUS", at=time(20, 0))
        bank_emails.apply([self.kbank], [
            self.email("xxx-x-x1234-x", date(2026, 12, 11), "-50", "EVENING SHOP", time(20, 0, 30)),
            self.email("xxx-x-x1234-x", date(2026, 12, 11), "-50", "MORNING SHOP", time(9, 0, 10))])
        early.refresh_from_db(); late.refresh_from_db()
        self.assertEqual((early.payee, late.payee), ("MORNING SHOP", "EVENING SHOP"))

    def test_a_payee_typed_before_is_kept(self):
        t = self.tx(self.bbl, date(2026, 10, 25), "-40", payee="My noodle place")
        bank_emails.apply([self.bbl], [self.email("006-1-xxx567", date(2026, 10, 25), "-40", "NOODLE SHOP TEST")])
        t.refresh_from_db()
        self.assertEqual(t.payee, "My noodle place")

    def test_suggestions_learn_by_payee(self):
        food = Category.objects.create(name_en="Food")
        noodles = Category.objects.create(name_en="Noodles", parent=food)
        self.tx(self.bbl, date(2026, 10, 1), "-40", payee="NOODLE SHOP TEST", category=noodles, confirmed=True)
        self.tx(self.bbl, date(2026, 10, 2), "-55", payee="OTHER SHOP", category=food, confirmed=True)
        new = self.tx(self.bbl, date(2026, 10, 25), "-45", payee="NOODLE SHOP TEST")
        none = self.tx(self.bbl, date(2026, 10, 26), "-45")
        liked = suggest.like_before(self.me, [new, none])
        self.assertEqual(liked[new.pk].choices[0].category_id, noodles.pk)
        self.assertNotIn(none.pk, liked)              # "PMT. PROMPTPAY mPhone" alone: nothing to learn

    def test_upload_page(self):
        self.tx(self.bbl, date(2026, 10, 25), "-40")
        data = {"format": bank_emails.FORMAT, "version": 1, "movements": [
            {"bank": "bbl", "account": "006-1-xxx567", "date": "2026-10-25", "time": "07:53:15",
             "amount": "-40.00", "payee": "NOODLE SHOP TEST", "kind": "payment"},
            {"bank": "bbl", "account": "006-1-xxx567", "date": "2026-10-27", "time": None,
             "amount": "-12.00", "payee": "NOT IN THE APP", "kind": "payment"},
            {"bank": "kbank", "account": "xxx-x-x7777-x", "date": "2026-10-27", "time": None,
             "amount": "-5.00", "payee": "OTHER ACCOUNT", "kind": "payment"}]}
        upload = SimpleUploadedFile("bank_emails.json", json.dumps(data).encode(), "application/json")
        page = self.client.post(reverse("import_emails"), {"file": upload}).content.decode()
        # First the preview: nothing saved yet.
        self.assertIn("1 movements would change: 1 get the payee, 1 the time.", page)
        self.assertIn("NOODLE SHOP TEST", page)
        self.assertIn("NOT IN THE APP", page)
        self.assertIn("xxx-x-x7777-x (1)", page)              # an account not in the app
        self.assertEqual(Transaction.objects.get(date=date(2026, 10, 25)).payee, "")
        # Then Fill in: the file was kept on the server.
        page = self.client.post(reverse("import_emails"), {"confirm": "1"}, follow=True).content.decode()
        self.assertIn("Filled in: 1 movements got the payee, 1 the time.", page)
        self.assertEqual(Transaction.objects.get(date=date(2026, 10, 25)).payee, "NOODLE SHOP TEST")
        User.objects.filter(pk=self.me.pk).update(is_staff=True)          # Review is for the admin
        review = self.client.get(reverse("review") + "?q=noodle").content.decode()
        self.assertIn("→ NOODLE SHOP TEST", review)

    def test_leave_out_and_cancel(self):
        keep = self.tx(self.bbl, date(2026, 10, 25), "-40")
        out = self.tx(self.bbl, date(2026, 10, 26), "-60")
        data = {"format": bank_emails.FORMAT, "version": 1, "movements": [
            {"bank": "bbl", "account": "006-1-xxx567", "date": "2026-10-25", "time": None,
             "amount": "-40.00", "payee": "SHOP A", "kind": "payment"},
            {"bank": "bbl", "account": "006-1-xxx567", "date": "2026-10-26", "time": None,
             "amount": "-60.00", "payee": "SHOP B", "kind": "payment"}]}
        def upload():
            return SimpleUploadedFile("bank_emails.json", json.dumps(data).encode(), "application/json")
        self.client.post(reverse("import_emails"), {"file": upload()})
        self.client.post(reverse("import_emails"), {"cancel": "1"})
        page = self.client.post(reverse("import_emails"), {"confirm": "1"}, follow=True).content.decode()
        self.assertIn("The file is not here any more", page)          # cancelled: nothing kept
        self.assertFalse(Transaction.objects.exclude(payee="").exists())
        self.client.post(reverse("import_emails"), {"file": upload()})
        self.client.post(reverse("import_emails"), {"confirm": "1", "skip": [str(out.pk)]})
        keep.refresh_from_db(); out.refresh_from_db()
        self.assertEqual((keep.payee, out.payee), ("SHOP A", ""))

    def test_preview_saves_nothing(self):
        t = self.tx(self.bbl, date(2026, 10, 25), "-40")
        result = bank_emails.apply([self.bbl], [self.email("006-1-xxx567", date(2026, 10, 25), "-40", "SHOP A")],
                                   save=False)
        t.refresh_from_db()
        self.assertEqual((len(result.changes), result.changes[0].payee, t.payee), (1, "SHOP A", ""))
        self.assertEqual(result.changes[0].tx.payee, "")          # shown as it is now

    def test_not_an_emails_file(self):
        upload = SimpleUploadedFile("x.json", b'{"hello": 1}', "application/json")
        page = self.client.post(reverse("import_emails"), {"file": upload}).content.decode()
        self.assertIn("This is not a bank emails file", page)


class GapTests(TestCase):
    """Days with no statement between two imported ones: their emails can be
    added as movements, plus "Not in the emails" for the difference to the
    next statement's balance."""

    def setUp(self):
        from .models import ImportBatch
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.bbl = Account.objects.create(name="Bangkok Bank", currency="THB", owner=self.me,
                                          bank_ref="0061234567", opening_balance=D("100"),
                                          opening_date=date(2025, 1, 1))
        jan = ImportBatch.objects.create(account=self.bbl, parser="bbl_pdf", filename="jan.pdf", file_sha256="1",
                                         status="confirmed", period_start=date(2025, 1, 1),
                                         period_end=date(2025, 1, 31), opening_balance=D("100"),
                                         closing_balance=D("80"), created_by=self.me)
        ImportBatch.objects.create(account=self.bbl, parser="bbl_pdf", filename="apr.pdf", file_sha256="2",
                                   status="confirmed", period_start=date(2025, 4, 1), period_end=date(2025, 4, 30),
                                   opening_balance=D("500"), closing_balance=D("500"), created_by=self.me)
        self.jan = Transaction.objects.create(account=self.bbl, date=date(2025, 1, 10), amount=D("-20"),
                                              original_amount=D("-20"), original_currency="THB",
                                              bank_description="PMT. PROMPTPAY mPhone", import_batch=jan,
                                              fingerprint="x", created_by=self.me)
        self.client.login(username="alex", password="pw-test-123456")

    def emails(self):
        e = lambda day, amount, payee="", kind="payment", at=None: bank_emails.Email(
            bank="bbl", account="006-1-xxx567", day=day, at=at, amount=D(amount), payee=payee, kind=kind)
        return [e(date(2025, 1, 10), "-20", "JANUARY SHOP"),                         # has its movement
                e(date(2025, 2, 10), "-30", "NOODLE SHOP TEST", at=time(12, 5, 7)),
                e(date(2025, 2, 10), "-30", kind="alert", at=time(12, 5)),           # the same payment
                e(date(2025, 3, 1), "1000", kind="alert"),                           # money in
                e(date(2025, 3, 5), "-200", "ATM TEST", kind="atm"),
                e(date(2025, 5, 3), "-5", "AFTER THE LAST STATEMENT")]

    def test_the_preview_shows_the_gap_and_adds_nothing(self):
        result = bank_emails.apply([self.bbl], self.emails(), save=False)
        [gap] = result.gaps
        self.assertEqual((gap.start, gap.end, gap.before, gap.after, gap.existing),
                         (date(2025, 2, 1), date(2025, 3, 31), D("80"), D("500"), D("0")))
        self.assertEqual([e.amount for e in gap.emails], [D("-30"), D("1000"), D("-200")])
        self.assertEqual((gap.money_in, gap.money_out, gap.difference), (D("1000"), D("-230"), D("-350")))
        self.assertEqual([e.payee for _a, e in result.unmatched], ["AFTER THE LAST STATEMENT"])
        self.assertEqual(Transaction.objects.count(), 1)
        bank_emails.apply([self.bbl], self.emails())               # Fill in without the tick
        self.assertEqual(Transaction.objects.count(), 1)

    def test_ticked_the_emails_become_movements(self):
        gap = bank_emails.apply([self.bbl], self.emails(), save=False).gaps[0]
        result = bank_emails.apply([self.bbl], self.emails(), fill={gap.key}, user=self.me)
        self.assertEqual([(n, diff) for _g, n, diff in result.added], [(3, D("-350"))])
        added = list(Transaction.objects.filter(source=bank_emails.SOURCE).order_by("date"))
        self.assertEqual([(t.date, t.time, t.amount, t.payee, t.bank_description) for t in added], [
            (date(2025, 2, 10), time(12, 5, 7), D("-30"), "NOODLE SHOP TEST", "EMAIL PAYMENT"),
            (date(2025, 3, 1), None, D("1000"), "", "EMAIL DEPOSIT"),
            (date(2025, 3, 5), None, D("-200"), "ATM TEST", "EMAIL CASH WITHDRAWAL ATM")])
        self.assertFalse(any(t.confirmed or t.category_id or t.import_batch_id or t.fingerprint for t in added))
        rest = Transaction.objects.get(source=bank_emails.SOURCE_DIFFERENCE)
        self.assertEqual((rest.date, rest.amount, rest.description, rest.confirmed),
                         (date(2025, 3, 31), D("-350"), "Not in the emails", False))
        self.assertIn("80", rest.note)
        self.bbl.refresh_from_db()
        self.assertEqual(self.bbl.balance(date(2025, 3, 31)), D("500"))    # = the April statement
        # The same file again: every email has its movement now.
        again = bank_emails.apply([self.bbl], self.emails(), fill={gap.key}, user=self.me)
        self.assertEqual((again.gaps, again.added), ([], []))
        self.assertEqual(Transaction.objects.count(), 5)

    def test_suggestions_go_by_the_payee_not_by_the_email_text(self):
        for e in self.emails():
            text = bank_emails.bank_text(e)
            self.assertFalse(suggest.names_payee(suggest.text_key(text)), text)
        self.assertEqual(suggest.match_key("EMAIL PAYMENT", "EMAIL PAYMENT", "NOODLE SHOP TEST"), "p:noodleshoptest")
        self.assertEqual(suggest.match_key("EMAIL DEPOSIT", "EMAIL DEPOSIT", ""), "")

    def test_upload_page(self):
        data = {"format": bank_emails.FORMAT, "version": 1, "movements": [
            {"bank": "bbl", "account": "006-1-xxx567", "date": e.day.isoformat(),
             "time": e.at.isoformat() if e.at else None, "amount": str(e.amount), "payee": e.payee, "kind": e.kind}
            for e in self.emails()]}
        upload = SimpleUploadedFile("bank_emails.json", json.dumps(data).encode(), "application/json")
        page = self.client.post(reverse("import_emails"), {"file": upload}).content.decode()
        self.assertIn("no statement. Add the 3 movements of these emails", page)
        self.assertIn("Not in the emails", page)
        self.assertIn("-350.00", page)
        self.assertIn('name="fill" value="%s:2025-02-01"' % self.bbl.pk, page)
        page = self.client.post(reverse("import_emails"), {"confirm": "1", "fill": f"{self.bbl.pk}:2025-02-01"},
                                follow=True).content.decode()
        self.assertIn("3 movements added from the emails, and “Not in the emails” for -350.00", page)
        self.assertEqual(Transaction.objects.filter(source__startswith="emails").count(), 4)
