"""Core rules: visibility of accounts, exchange rates, quick add (signs, two
currencies, offline duplicates), language per user, create_household.
"""

import uuid
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import fx
from .models import Account, FxRate, Profile, Transaction
from .services import add_transaction

User = get_user_model()


def make_users():
    me = User.objects.create_user("alex", password="pw-test-123456")
    her = User.objects.create_user("partner", password="pw-test-123456")
    return me, her


class VisibilityTests(TestCase):
    def setUp(self):
        self.me, self.her = make_users()
        self.shared = Account.objects.create(name="Joint", currency="THB", owner=self.me,
                                             visibility=Account.SHARED)
        self.mine = Account.objects.create(name="Fineco", currency="EUR", owner=self.me,
                                           visibility=Account.PERSONAL)
        self.secret = Account.objects.create(name="Secret", currency="EUR", owner=self.me,
                                             visibility=Account.HIDDEN)
        self.hers = Account.objects.create(name="Krungsri", currency="THB", owner=self.her,
                                           visibility=Account.PERSONAL)

    def test_owner_sees_everything_of_theirs(self):
        visible = set(Account.objects.visible_to(self.me))
        self.assertEqual(visible, {self.shared, self.mine, self.secret, self.hers})

    def test_hidden_account_is_invisible_to_the_other_user(self):
        visible = set(Account.objects.visible_to(self.her))
        self.assertEqual(visible, {self.shared, self.mine, self.hers})
        self.assertNotIn(self.secret, visible)

    def test_personal_account_of_other_user_is_read_only(self):
        usable = set(Account.objects.usable_by(self.her))
        self.assertEqual(usable, {self.shared, self.hers})

    def test_hidden_transactions_are_invisible(self):
        add_transaction(user=self.me, account=self.secret, date=date(2026, 11, 1),
                        direction="out", amount="50", currency="EUR")
        self.assertEqual(Transaction.objects.visible_to(self.her).count(), 0)
        self.assertEqual(Transaction.objects.visible_to(self.me).count(), 1)

    def test_hidden_account_never_reaches_her_pages(self):
        self.client.login(username="partner", password="pw-test-123456")
        for name in ("home", "add", "transactions"):
            resp = self.client.get(reverse(name))
            self.assertNotContains(resp, "Secret", msg_prefix=name)

    def test_cannot_add_to_other_users_personal_account(self):
        self.client.login(username="partner", password="pw-test-123456")
        resp = self.client.post(reverse("add"), {
            "direction": "out", "amount": "10", "currency": "EUR",
            "account": self.mine.pk, "date": "2026-11-01",
        })
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Transaction.objects.count(), 0)


    def test_add_spent_by_someone_else(self):
        """She paid with my card: the movement is on my account but hers."""
        self.client.login(username="alex", password="pw-test-123456")
        page = self.client.get(reverse("add"))
        self.assertContains(page, 'id="who-spent"')
        self.assertContains(page, f'value="u{self.her.pk}"')
        base = {"direction": "out", "amount": "10", "currency": "EUR",
                "account": self.mine.pk, "date": "2026-11-01"}
        for who in (f"u{self.her.pk}", "shared", f"u{self.me.pk}", ""):
            resp = self.client.post(reverse("add"), {**base, "who": who})
            self.assertEqual(resp.status_code, 302, who)
        her_tx, shared, mine, default = Transaction.objects.order_by("id")
        self.assertEqual((her_tx.spent_by, her_tx.shared_expense), (self.her, False))
        self.assertEqual(her_tx.spender, self.her)
        self.assertEqual((shared.spent_by, shared.shared_expense), (None, True))
        # Me on my own account is the default: stored empty, follows the account.
        self.assertEqual((mine.spent_by, mine.shared_expense), (None, False))
        self.assertEqual((default.spent_by, default.shared_expense), (None, False))

    def test_add_transfer_ignores_who(self):
        self.client.login(username="alex", password="pw-test-123456")
        self.client.post(reverse("add"), {
            "direction": "transfer", "amount": "10", "currency": "EUR", "account": self.mine.pk,
            "to_account": self.secret.pk, "date": "2026-11-01", "who": f"u{self.her.pk}"})
        self.assertEqual(Transaction.objects.filter(spent_by__isnull=False).count(), 0)


class FxTests(TestCase):
    def setUp(self):
        FxRate.objects.create(date=date(2026, 11, 20), base="EUR", quote="THB",
                              rate=Decimal("38.50"))
        FxRate.objects.create(date=date(2026, 11, 20), base="EUR", quote="USD",
                              rate=Decimal("1.05"))

    def test_uses_last_rate_on_or_before_date(self):
        # 2026-11-22 is a Sunday: no rate that day, Friday's rate is used.
        self.assertEqual(fx.rate_on("EUR", "THB", date(2026, 11, 22)), Decimal("38.50"))

    def test_inverse_rate(self):
        self.assertEqual(fx.convert(Decimal("385"), "THB", "EUR", date(2026, 11, 22)),
                         Decimal("10.00"))

    def test_cross_rate_through_eur(self):
        self.assertEqual(fx.convert(Decimal("38.50"), "THB", "USD", date(2026, 11, 22)),
                         Decimal("1.05"))

    def test_no_rate_before_date_raises(self):
        with self.assertRaises(fx.RateNotFound):
            fx.rate_on("EUR", "THB", date(2026, 11, 19))


class AddTransactionTests(TestCase):
    def setUp(self):
        self.me, _ = make_users()
        self.fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        FxRate.objects.create(date=date(2026, 11, 20), base="EUR", quote="THB",
                              rate=Decimal("38.50"))

    def test_expense_is_negative(self):
        tx, _ = add_transaction(user=self.me, account=self.fineco, date=date(2026, 11, 21),
                                direction="out", amount="12.50", currency="EUR")
        self.assertEqual(tx.amount, Decimal("-12.50"))
        self.assertFalse(tx.amount_is_estimated)

    def test_foreign_currency_is_estimated(self):
        tx, _ = add_transaction(user=self.me, account=self.fineco, date=date(2026, 11, 21),
                                direction="out", amount="500", currency="THB")
        self.assertEqual(tx.original_amount, Decimal("-500"))
        self.assertEqual(tx.original_currency, "THB")
        self.assertEqual(tx.amount, Decimal("-12.99"))     # 500 / 38.50
        self.assertTrue(tx.amount_is_estimated)

    def test_charged_amount_is_used_when_given(self):
        tx, _ = add_transaction(user=self.me, account=self.fineco, date=date(2026, 11, 21),
                                direction="out", amount="500", currency="THB",
                                charged_amount="13.21")
        self.assertEqual(tx.amount, Decimal("-13.21"))
        self.assertFalse(tx.amount_is_estimated)

    def test_same_client_uuid_is_stored_once(self):
        key = uuid.uuid4()
        first, created1 = add_transaction(user=self.me, account=self.fineco,
                                          date=date(2026, 11, 21), direction="out",
                                          amount="5", currency="EUR", client_uuid=key)
        second, created2 = add_transaction(user=self.me, account=self.fineco,
                                           date=date(2026, 11, 21), direction="out",
                                           amount="5", currency="EUR", client_uuid=key)
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_balance(self):
        self.fineco.opening_balance = Decimal("100")
        self.fineco.save()
        add_transaction(user=self.me, account=self.fineco, date=date(2026, 11, 21),
                        direction="out", amount="30", currency="EUR")
        add_transaction(user=self.me, account=self.fineco, date=date(2026, 11, 22),
                        direction="in", amount="5", currency="EUR")
        self.assertEqual(self.fineco.balance(date(2026, 11, 21)), Decimal("70"))
        self.assertEqual(self.fineco.balance(), Decimal("75"))


class QuickAddViewTests(TestCase):
    def setUp(self):
        self.me, _ = make_users()
        self.cash = Account.objects.create(name="Cash", currency="THB", owner=self.me,
                                           kind=Account.CASH)
        self.data = {"direction": "out", "amount": "70", "currency": "THB",
                     "account": self.cash.pk, "date": "2026-11-21",
                     "client_uuid": str(uuid.uuid4())}

    def test_phone_submit_gets_201_and_retry_is_not_duplicated(self):
        self.client.login(username="alex", password="pw-test-123456")
        for _ in range(2):
            resp = self.client.post(reverse("add"), self.data,
                                    headers={"X-Requested-With": "fetch"})
            self.assertEqual(resp.status_code, 201)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_logged_out_submit_is_not_201(self):
        # The phone keeps the entry in its queue unless it receives 201.
        resp = self.client.post(reverse("add"), self.data,
                                headers={"X-Requested-With": "fetch"})
        self.assertNotEqual(resp.status_code, 201)
        self.assertEqual(Transaction.objects.count(), 0)


class LanguageTests(TestCase):
    def setUp(self):
        self.me, self.her = make_users()

    def test_each_user_sees_their_language(self):
        Profile.objects.filter(user=self.me).update(language="it")
        Profile.objects.filter(user=self.her).update(language="th")
        self.client.login(username="alex", password="pw-test-123456")
        self.assertContains(self.client.get(reverse("add")), "Nuovo movimento")
        self.client.login(username="partner", password="pw-test-123456")
        self.assertContains(self.client.get(reverse("add")), "รายการใหม่")


class CreateHouseholdTests(TestCase):
    def test_creates_admin_and_partner_with_preferences(self):
        from io import StringIO
        from unittest import mock

        from django.core.management import call_command

        answers = iter(["a-long-password-1", "a-long-password-1",
                        "another-password-2", "another-password-2"])
        with mock.patch("getpass.getpass", lambda prompt="": next(answers)):
            call_command("create_household", stdout=StringIO())
        me = User.objects.get(username="alex")
        other = User.objects.get(username="partner")
        self.assertTrue(me.is_superuser and me.is_staff)
        self.assertFalse(other.is_staff)
        self.assertTrue(me.check_password("a-long-password-1"))
        self.assertTrue(other.check_password("another-password-2"))
        self.assertEqual((me.profile.language, me.profile.display_currency), ("it", "EUR"))
        self.assertEqual((other.profile.language, other.profile.display_currency), ("en", "EUR"))

    def test_running_again_keeps_the_passwords(self):
        from io import StringIO

        from django.core.management import call_command

        call_command("create_household", "--no-input", stdout=StringIO())
        other = User.objects.get(username="partner")
        other.set_password("kept-password-123")
        other.save()
        call_command("create_household", "--no-input", stdout=StringIO())
        other.refresh_from_db()
        self.assertTrue(other.check_password("kept-password-123"))
