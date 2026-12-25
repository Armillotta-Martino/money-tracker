"""Cash wallets: ATM withdrawals go in, counting finds what was not written down."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
import tempfile
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from . import cash, importing, reports
from .importers import ParsedLine
from .models import Account, Category, Transaction
from .tests_import import statement, upload

User = get_user_model()


def tx(account, d, amount, bank="", category=None, original=None, currency=None):
    return Transaction.objects.create(
        account=account, date=d, amount=D(amount),
        original_amount=D(original or amount), original_currency=currency or account.currency,
        bank_description=bank, category=category, created_by=account.owner)


class CashTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.her,
                                            visibility=Account.SHARED)
        self.fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        self.wallet = Account.objects.create(name="Cash THB", kind=Account.CASH, currency="THB",
                                             owner=self.me, visibility=Account.SHARED,
                                             opening_date=date(2026, 12, 1))
        banks = Category.objects.create(name_en="Banks")
        self.withdraw = Category.objects.create(name_en="Withdraw", parent=banks,
                                                counts_as_spending=True)
        food = Category.objects.create(name_en="Food")
        self.market = Category.objects.create(name_en="Market", parent=food,
                                              counts_as_spending=True)

    def spending(self, start=date(2026, 12, 1), end=date(2026, 12, 31)):
        return reports.summarize(self.me, start, end, "THB",
                                 accounts=Account.objects.filter(currency="THB")).spending

    def test_an_atm_withdrawal_is_a_transfer_into_the_wallet(self):
        atm = tx(self.kbank, date(2026, 12, 3), "-2000", "Cash Withdrawal ATM NORTH MARKET")
        self.assertEqual(self.spending(), D("2000"))
        cash_in = cash.move(self.me, atm)
        atm.refresh_from_db()
        self.assertEqual((cash_in.account, cash_in.amount, atm.transfer_peer),
                         (self.wallet, D("2000"), cash_in))
        self.assertEqual(self.spending(), D("0"))               # not spent yet
        self.assertEqual(self.wallet.balance(), D("2000"))
        tx(self.wallet, date(2026, 12, 4), "-350", "", category=self.market)
        self.assertEqual(self.spending(), D("350"))             # spent, with its category

    def test_which_lines_are_withdrawals(self):
        for text in ("Cash Withdrawal ATM Ref Code", "CASH W/D ATM ATM CORNER",
                     "Cardless Withd... ATM", "Terminal No. S1ABC0000/Cardless ATM (CDM)",
                     "Prelevamento Carta N° ***** 333"):
            self.assertTrue(cash.is_atm(tx(self.kbank, date(2026, 12, 3), "-100", text)), text)
        for text in ("Annual Debit Card Fee ATM", "PMT. PROMPTPAY mPhone",
                     "Transfer Withdrawal K PLUS To SCB X9001"):
            self.assertFalse(cash.is_atm(tx(self.kbank, date(2026, 12, 3), "-100", text)), text)
        self.assertFalse(cash.is_atm(tx(self.kbank, date(2026, 12, 3), "100",
                                        "Cash Withdrawal ATM")))   # money in

    def test_before_the_opening_date_or_with_another_category_it_stays(self):
        old = tx(self.kbank, date(2026, 11, 28), "-1000", "Cash Withdrawal ATM")
        filed = tx(self.kbank, date(2026, 12, 3), "-1000", "Cash Withdrawal ATM",
                   category=self.market)
        sheets = tx(self.kbank, date(2026, 12, 3), "-500", "CASH W/D ATM", category=self.withdraw)
        self.assertIsNone(cash.move(self.me, old))
        self.assertIsNone(cash.move(self.me, filed))
        self.assertIsNotNone(cash.move(self.me, sheets))         # Banks › Withdraw does move

    def test_a_foreign_card_gives_baht(self):
        atm = tx(self.fineco, date(2026, 12, 5), "-55.40", "Prelevamento Carta N° ***** 333",
                 original="-2000", currency="THB")
        cash_in = cash.move(self.me, atm)
        self.assertEqual((cash_in.account, cash_in.amount), (self.wallet, D("2000")))

    def test_move_all_from_the_wallet_page(self):
        tx(self.kbank, date(2026, 12, 3), "-2000", "Cash Withdrawal ATM PTT Station")
        tx(self.kbank, date(2026, 12, 9), "-1000", "CASH W/D ATM ATM SUKHUMVIT")
        tx(self.kbank, date(2026, 12, 9), "-80", "PMT. PROMPTPAY mPhone")
        self.client.login(username="alex", password="pw-test-123456")
        page = self.client.get(reverse("account_edit", args=[self.wallet.pk]))
        self.assertContains(page, "Count the cash")
        self.assertEqual(len(page.context["wallet"]["waiting"]), 2)
        self.client.post(reverse("account_edit", args=[self.wallet.pk]), {"move_atm": "1"})
        self.assertEqual(self.wallet.balance(), D("3000"))
        self.assertEqual(cash.waiting(self.me, self.wallet), [])

    def test_counting_records_what_was_not_written_down(self):
        cash.move(self.me, tx(self.kbank, date(2026, 12, 3), "-3000", "Cash Withdrawal ATM"))
        tx(self.wallet, date(2026, 12, 4), "-500", category=self.market)
        self.client.login(username="alex", password="pw-test-123456")
        self.client.post(reverse("account_edit", args=[self.wallet.pk]),
                         {"count_cash": "1", "counted": "1,800", "date": "2026-12-10"})
        self.assertEqual(self.wallet.balance(date(2026, 12, 10)), D("1800"))
        diff = Transaction.objects.get(account=self.wallet, category__name_en="Not tracked")
        self.assertEqual((diff.amount, diff.category.parent.name_en), (D("-700"), "Cash"))
        self.assertEqual(self.spending(), D("1200"))              # 500 market + 700 not tracked
        self.assertIsNone(cash.count(self.me, self.wallet, D("1800"), date(2026, 12, 10)))
        for bad in ("nan", "inf", "-Infinity"):       # a message, not a crash
            resp = self.client.post(reverse("account_edit", args=[self.wallet.pk]),
                                    {"count_cash": "1", "counted": bad, "date": "2026-12-10"})
            self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.wallet.balance(date(2026, 12, 10)), D("1800"))

    def test_the_import_moves_new_withdrawals(self):
        lines = [ParsedLine(date=date(2026, 12, 3), amount=D("-2000"),
                            description="Cash Withdrawal ATM NORTH MARKET"),
                 ParsedLine(date=date(2026, 12, 4), amount=D("-120"),
                            description="Payment K PLUS Paid for Ref X1"),
                 ParsedLine(date=date(2026, 12, 5), amount=D("5000"),
                            description="Transfer Deposit")]
        st = statement(lines, opening="0", closing="2880", currency="THB")
        with override_settings(MEDIA_ROOT=tempfile.mkdtemp()),                 mock.patch.dict(importing.PARSERS, {"fake": lambda f, password=None: st}):
            batch = importing.create_preview(user=self.me, account=self.kbank, parser="fake",
                                             uploaded_file=upload())
            importing.confirm(batch, user=self.me)
        self.assertEqual(self.wallet.balance(), D("2000"))
        atm = Transaction.objects.get(account=self.kbank, amount=D("-2000"))
        self.assertEqual(atm.transfer_peer.account, self.wallet)

    def test_the_overview_shows_the_wallet(self):
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("home"))
        names = [a["account"].name for g in resp.context["groups"].values() for a in g]
        self.assertIn("Cash THB", names)


class OtherSideTests(TestCase):
    """Edit page: "Moved to another account" creates the other side and links it."""
    setUp = CashTests.setUp
    spending = CashTests.spending

    def test_withdrawal_into_the_wallet_from_the_edit_page(self):
        atm = tx(self.kbank, date(2026, 12, 3), "-2000", "Cash W/D at the counter", category=self.market)
        self.client.login(username="alex", password="pw-test-123456")
        page = self.client.get(reverse("transaction_edit", args=[atm.pk]) + "?panel=1")
        self.assertContains(page, 'value="create_other_side"')
        self.assertContains(page, f'<option value="{self.wallet.pk}">Cash THB (THB)</option>', html=True)
        atm2 = tx(self.kbank, date(2026, 11, 20), "-500", "Cash Withdrawal ATM MAKRO")
        page2 = self.client.get(reverse("transaction_edit", args=[atm2.pk]))
        self.assertContains(page2, f'<option value="{self.wallet.pk}" selected>Cash THB (THB)</option>', html=True)
        next_url = reverse("transaction_edit", args=[atm.pk]) + "?panel=1"
        resp = self.client.post(reverse("transfers"), {
            "action": "create_other_side", "tx": atm.pk, "account": self.wallet.pk,
            "amount": "", "next": next_url})
        self.assertRedirects(resp, next_url, fetch_redirect_response=False)
        atm.refresh_from_db()
        cash_in = atm.transfer_peer
        self.assertEqual((cash_in.account, cash_in.amount, cash_in.date),
                         (self.wallet, D("2000"), date(2026, 12, 3)))
        self.assertEqual(self.spending(), D("0"))              # moved, not spent
        self.assertEqual(atm.category, cash_in.category)       # both Banks › Giroconto
        # Linked now: the choice is gone, and doing it again changes nothing.
        self.assertNotContains(self.client.get(next_url), 'value="create_other_side"')
        self.client.post(reverse("transfers"), {"action": "create_other_side", "tx": atm.pk,
                                                "account": self.wallet.pk})
        self.assertEqual(Transaction.objects.filter(account=self.wallet).count(), 1)

    def test_money_in_came_from_another_account_with_its_amount(self):
        got = tx(self.kbank, date(2026, 12, 5), "3800")
        from . import transfers
        other = transfers.create_other_side(self.me, got, self.fineco, D("100"))
        got.refresh_from_db()
        self.assertEqual((other.account, other.amount, got.transfer_peer), (self.fineco, D("-100"), other))

    def test_not_on_an_account_she_cannot_use(self):
        mine = Account.objects.create(name="Mine", currency="THB", owner=self.me)
        t = tx(mine, date(2026, 12, 5), "-50")
        from . import transfers
        with self.assertRaises(transfers.NotAllowed):
            transfers.create_other_side(self.her, t, self.wallet)
