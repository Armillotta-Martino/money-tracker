"""Transfers between own accounts: suggestions, link / unlink / dismiss, visibility."""

from datetime import date
from decimal import Decimal
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import reports, transfers
from .models import Account, Category, FxRate, Transaction, TransferDismissal

User = get_user_model()


def tx(account, day, amount, text="", category=None):
    return Transaction.objects.create(
        account=account, date=date(2026, 10, day), amount=Decimal(amount),
        original_amount=Decimal(amount), original_currency=account.currency,
        bank_description=text, category=category, created_by=account.owner)


class TransferTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        self.bbl = Account.objects.create(name="BBL", currency="THB", owner=self.me,
                                          bank_ref="1234567890")
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.me)
        self.secret = Account.objects.create(name="Secret", currency="THB", owner=self.me,
                                             visibility=Account.HIDDEN)
        self.joint = Account.objects.create(name="Joint", currency="THB", owner=self.me,
                                            visibility=Account.SHARED)
        FxRate.objects.create(date=date(2026, 10, 1), base="EUR", quote="THB",
                              rate=Decimal("38.00"))

    def pairs(self, user=None):
        return [(c.out_tx, c.in_tx) for c in transfers.find_candidates(user or self.me)]

    def test_same_currency_same_amount_is_suggested(self):
        out = tx(self.kbank, 15, "-500", "Transfer Withdrawal To BBL X7890")
        inn = tx(self.bbl, 15, "500", "TRF FROM KBANK")
        [c] = transfers.find_candidates(self.me)
        self.assertEqual((c.out_tx, c.in_tx), (out, inn))
        self.assertEqual(c.reason, "account number")

    def test_different_amount_is_not_suggested(self):
        tx(self.kbank, 15, "-500")
        tx(self.bbl, 15, "499")
        self.assertEqual(self.pairs(), [])

    def test_too_far_apart_is_not_suggested(self):
        tx(self.kbank, 1, "-500")
        tx(self.bbl, 9, "500")
        self.assertEqual(self.pairs(), [])

    def test_other_currency_within_fx_tolerance(self):
        # 1000 EUR at 38 = 38,000 THB; Remitly gives 37,240 (98%).
        out = tx(self.fineco, 2, "-1000", "BONIFICO A REMITLY")
        inn = tx(self.bbl, 4, "37240", "REMITLY")
        [c] = transfers.find_candidates(self.me)
        self.assertEqual((c.out_tx, c.in_tx), (out, inn))
        self.assertEqual(c.received_percent, Decimal("98.0"))

    def test_other_currency_outside_tolerance(self):
        tx(self.fineco, 2, "-1000", "BONIFICO")
        tx(self.bbl, 4, "30000", "REMITLY")      # 79%
        self.assertEqual(self.pairs(), [])

    def test_each_leg_is_used_once_best_first(self):
        out = tx(self.kbank, 15, "-500", "Transfer To BBL X7890")
        tx(self.joint, 16, "500")
        best = tx(self.bbl, 15, "500")
        self.assertEqual(self.pairs(), [(out, best)])

    def test_categorised_spending_is_not_a_candidate(self):
        food = Category.objects.create(name_en="Food")
        tx(self.kbank, 15, "-500", category=food)
        tx(self.bbl, 15, "500")
        self.assertEqual(self.pairs(), [])

    def test_link_sets_peer_and_category_and_leaves_the_overview(self):
        out = tx(self.kbank, 15, "-500", "Transfer To BBL X7890")
        inn = tx(self.bbl, 15, "500")
        before = reports.summarize(self.me, date(2026, 10, 1), date(2026, 10, 31), "THB")
        self.assertEqual((before.income, before.spending), (Decimal("500"), Decimal("500")))

        transfers.link(self.me, out, inn)
        out.refresh_from_db()
        inn.refresh_from_db()
        self.assertEqual(out.transfer_peer, inn)
        self.assertEqual(inn.transfer_peer, out)
        self.assertTrue(out.category.is_internal_transfer)
        after = reports.summarize(self.me, date(2026, 10, 1), date(2026, 10, 31), "THB")
        self.assertEqual((after.income, after.spending), (Decimal("0"), Decimal("0")))
        self.assertEqual(self.pairs(), [])

    def test_unlink_restores(self):
        out = tx(self.kbank, 15, "-500")
        inn = tx(self.bbl, 15, "500")
        transfers.link(self.me, out, inn)
        transfers.unlink(self.me, inn)
        out.refresh_from_db()
        inn.refresh_from_db()
        self.assertIsNone(out.transfer_peer)
        self.assertIsNone(inn.category)
        self.assertEqual(self.pairs(), [(out, inn)])

    def test_dismissed_pair_is_not_suggested_again(self):
        out = tx(self.kbank, 15, "-500")
        inn = tx(self.bbl, 15, "500")
        transfers.dismiss(self.me, out, inn)
        self.assertEqual(self.pairs(), [])
        self.assertEqual(TransferDismissal.objects.count(), 1)

    def test_partner_gets_no_suggestion_with_a_hidden_account(self):
        tx(self.joint, 15, "-500")
        tx(self.secret, 15, "500")
        self.assertEqual(len(self.pairs(self.me)), 1)
        self.assertEqual(self.pairs(self.her), [])

    def test_partner_never_sees_the_hidden_account_name(self):
        out = tx(self.joint, 15, "-500", "ATM")
        inn = tx(self.secret, 15, "500")
        transfers.link(self.me, out, inn)
        self.client.login(username="partner", password="pw-test-123456")
        for name in ("home", "transactions"):
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, "Secret", msg_prefix=name)
        # The old Transfers page is gone (merged into the admin's Review page).
        self.assertRedirects(self.client.get(reverse("transfers")), reverse("home"))
        # The edit page of her shared movement does not name the hidden account.
        resp = self.client.get(reverse("transaction_edit", args=[out.pk]))
        self.assertNotContains(resp, "Secret")
        # Nor can she unlink it.
        resp = self.client.post(reverse("transfers"), {"action": "unlink", "tx": out.pk})
        out.refresh_from_db()
        self.assertEqual(out.transfer_peer, inn)

    def test_owner_sees_the_link(self):
        out = tx(self.kbank, 15, "-500")
        inn = tx(self.bbl, 15, "500")
        transfers.link(self.me, out, inn)
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("transactions"))
        self.assertContains(resp, "KBank → BBL")

    def test_page_link_and_dismiss(self):
        out = tx(self.kbank, 15, "-500")
        inn = tx(self.bbl, 15, "500")
        self.me.is_staff = True
        self.me.save()
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("home"))
        self.assertContains(resp, reverse("review") + "#transfers")
        resp = self.client.get(reverse("review"))
        self.assertContains(resp, "It is a transfer")
        resp = self.client.post(reverse("transfers"),
                                {"action": "link", "out": out.pk, "in": inn.pk})
        self.assertRedirects(resp, reverse("review") + "#transfers",
                             fetch_redirect_response=False)
        out.refresh_from_db()
        self.assertEqual(out.transfer_peer_id, inn.pk)

    def test_cannot_link_through_the_page_without_seeing_both(self):
        out = tx(self.joint, 15, "-500")
        inn = tx(self.secret, 15, "500")
        self.client.login(username="partner", password="pw-test-123456")
        resp = self.client.post(reverse("transfers"),
                                {"action": "link", "out": out.pk, "in": inn.pk})
        self.assertEqual(resp.status_code, 404)
        out.refresh_from_db()
        self.assertIsNone(out.transfer_peer)


class AdminTransferTests(TestCase):
    """The admin reviews transfers between accounts that are not his."""

    def test_admin_links_partner_accounts(self):
        me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        her = User.objects.create_user("partner", password="pw-test-123456")
        kbank = Account.objects.create(name="KBank", currency="THB", owner=her)
        bbl = Account.objects.create(name="BBL", currency="THB", owner=her)
        out = tx(kbank, 15, "-500", "Transfer Withdrawal To BBL")
        inn = tx(bbl, 15, "500")
        self.assertEqual([(c.out_tx, c.in_tx) for c in transfers.find_candidates(me)],
                         [(out, inn)])
        transfers.link(me, out, inn)
        out.refresh_from_db()
        self.assertEqual(out.transfer_peer, inn)


class OverviewCountTests(TestCase):
    def test_banner_counts_every_suggestion_like_review(self):
        me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        a = Account.objects.create(name="A", currency="THB", owner=me)
        b = Account.objects.create(name="B", currency="THB", owner=me)
        old = date(2024, 3, 1)           # far older than the last 60 days
        for amount in ("100", "200"):
            Transaction.objects.create(account=a, date=old, amount=D("-" + amount),
                                       original_amount=D("-" + amount), original_currency="THB",
                                       bank_description="TRF", created_by=me)
            Transaction.objects.create(account=b, date=old, amount=D(amount),
                                       original_amount=D(amount), original_currency="THB",
                                       created_by=me)
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("home"))
        self.assertEqual(resp.context["possible_transfers"], 2)
        self.assertEqual(len(self.client.get(reverse("review")).context["candidates"]), 2)


class TransfersCountedOnceTests(TransferTests):
    """Money between own accounts is never spending, also when its category
    says otherwise (December 2026: Remitly payments filed as "Withdraw")."""

    def test_a_remitly_payment_with_a_spending_category_is_suggested(self):
        withdraw = Category.objects.create(name_en="Withdraw", counts_as_spending=True)
        out = tx(self.fineco, 2, "-445.00", "Remitly Cork IE Carta N. ***** 222", category=withdraw)
        inn = tx(self.bbl, 3, "16560", "TRF. PROMPTPAY iBank")
        self.assertEqual(self.pairs(), [(out, inn)])
        transfers.link(self.me, out, inn)
        out.refresh_from_db()
        self.assertTrue(out.category.is_internal_transfer)

    def test_other_categorised_spending_still_is_not(self):
        food = Category.objects.create(name_en="Food", counts_as_spending=True)
        tx(self.fineco, 2, "-445.00", "LIDL CHIANGMAI", category=food)
        tx(self.bbl, 3, "16560")
        self.assertEqual(self.pairs(), [])

    def test_a_linked_pair_is_left_out_of_the_reports_whatever_its_category(self):
        food = Category.objects.create(name_en="Food", counts_as_spending=True)
        out = tx(self.kbank, 15, "-500", "TRF TO BBL")
        inn = tx(self.bbl, 15, "500")
        transfers.link(self.me, out, inn)
        Transaction.objects.filter(pk=out.pk).update(category=food)    # changed by hand later
        tx(self.kbank, 16, "-100", category=food)
        accounts = Account.objects.filter(pk__in=[self.kbank.pk, self.bbl.pk])
        month = reports.summarize(self.me, date(2026, 10, 1), date(2026, 10, 31), "THB",
                                  accounts=accounts)
        self.assertEqual((month.spending, month.income), (D("100"), D("0")))
        year = reports.year_by_category(self.me, 2026, "THB", accounts=accounts)
        self.assertEqual((year.expenses[9], year.income[9]), (D("100"), D("0")))
        _income, expenses = reports.month_movements(accounts, 2026, 10, "THB")
        self.assertEqual([abs(v) for _t, v in expenses], [D("100")])

    def test_link_the_sure_ones(self):
        sure_out = tx(self.kbank, 15, "-500", "Transfer To BBL X7890")     # account number
        sure_in = tx(self.bbl, 15, "500")
        tx(self.kbank, 20, "-700", "TRF")                                   # 2 days apart
        tx(self.joint, 22, "700")
        self.assertEqual(transfers.sure_count(self.me), 1)
        User.objects.filter(pk=self.me.pk).update(is_staff=True)          # Review is the admin's
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("review"))
        self.assertContains(resp, "Link the sure one")
        self.client.post(reverse("transfers"), {"action": "link_sure"})
        sure_out.refresh_from_db()
        self.assertEqual(sure_out.transfer_peer, sure_in)
        self.assertEqual(len(transfers.find_candidates(self.me)), 1)       # the other one waits
