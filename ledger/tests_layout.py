"""Overview with only the bank accounts, transfers never income or spending,
capital losses (minusvalenze) on the P&L page, and the menu groups."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import access, pnl
from .models import Account, CapitalGainEntry, Category, Transaction

User = get_user_model()


class Base(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.client.login(username="alex", password="pw-test-123456")
        self.fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me,
                                             opening_balance=D("1000"),
                                             opening_date=date(2020, 1, 1))

    def tx(self, account, amount, cat=None, d=None):
        return Transaction.objects.create(
            account=account, date=d or timezone.localdate(), amount=D(amount),
            original_amount=D(amount), original_currency=account.currency, category=cat,
            description="x", created_by=self.me)


class OverviewTests(Base):
    def test_only_bank_accounts_and_no_net_worth(self):
        Account.objects.create(name="ETH wallet", currency="EUR", owner=self.me,
                               kind=Account.CRYPTO, opening_balance=D("500"))
        resp = self.client.get(reverse("home"))
        self.assertContains(resp, "Fineco")
        self.assertNotContains(resp, "ETH wallet")
        self.assertNotContains(resp, "hero-parts")
        self.assertEqual(resp.context["total"], D("1000"))


class TransferTests(Base):
    def setUp(self):
        super().setUp()
        banks = Category.objects.create(name_en="Banks")
        self.movement = Category.objects.create(name_en="Movement", parent=banks,
                                                is_internal_transfer=True, counts_as_spending=False)
        food = Category.objects.create(name_en="Food")
        self.bar = Category.objects.create(name_en="Bar", parent=food)
        self.out_move = self.tx(self.fineco, "-300", self.movement)
        self.coffee = self.tx(self.fineco, "-3", self.bar)

    def test_movement_is_a_transfer(self):
        self.assertTrue(self.out_move.is_transfer)
        self.assertFalse(self.coffee.is_transfer)

    def test_filters(self):
        out = self.client.get(reverse("transactions"), {"type": "out"}).context["page"]
        self.assertEqual([t.pk for t in out], [self.coffee.pk])
        moves = self.client.get(reverse("transactions"), {"type": "transfer"}).context["page"]
        self.assertEqual([t.pk for t in moves], [self.out_move.pk])

    def test_shown_neutral_and_not_in_the_month(self):
        resp = self.client.get(reverse("transactions"))
        self.assertContains(resp, "amount transfer")
        home = self.client.get(reverse("home"))
        self.assertEqual(home.context["month"].spending, D("3"))


class LossTests(Base):
    def entry(self, d, taxable, used="0", tax="0", left="0"):
        CapitalGainEntry.objects.create(account=self.fineco, date=d, taxable=D(taxable),
                                        losses_used=D(used), tax=D(tax), losses_left=D(left))

    def test_oldest_loss_used_first_and_expiry(self):
        self.entry(date(2020, 3, 1), "-100", left="100")         # expires 31.12.2024
        self.entry(date(2022, 5, 1), "-200", left="300")         # expires 31.12.2026
        self.entry(date(2023, 6, 1), "150", used="150", left="150")
        result = pnl.losses(self.me, today=date(2026, 6, 1))
        [lot] = result.lots
        self.assertEqual((lot.made_on, lot.left), (date(2022, 5, 1), D("150")))
        self.assertEqual(result.available, D("150"))
        self.assertEqual(result.broker_left, D("150"))
        y2023 = next(y for y in result.years if y.year == 2023)
        self.assertEqual((y2023.used, y2023.tax_saved), (D("150"), D("39.00")))   # 26%
        self.assertEqual(result.expiring, [lot])                  # by the end of next year
        self.assertEqual(result.tax_value, D("39.00"))

    def test_unused_losses_expire(self):
        self.entry(date(2020, 3, 1), "-100", left="100")
        result = pnl.losses(self.me, today=date(2025, 1, 2))
        self.assertEqual(result.available, D("0"))
        self.assertEqual(next(y for y in result.years if y.year == 2024).expired, D("100"))

    def test_page(self):
        self.entry(date(2025, 3, 1), "-100", left="100")
        resp = self.client.get(reverse("pnl"))
        self.assertContains(resp, "minusvalenze")


class MenuGroupTests(Base):
    def test_groups_in_order_with_titles(self):
        items = access.nav_items(self.me)
        groups = [i["group"] for i in items]
        self.assertEqual(groups, sorted(groups, key=[g for g, _l, _c in access.GROUPS].index))
        titles = [i["group_title"] for i in items if i["group_title"]]
        self.assertEqual(len(titles), 4)
        self.assertEqual(items[0]["key"], "home")
        self.assertContains(self.client.get(reverse("home")), 'class="nav-group"')


class DetailAndSpenderTests(Base):
    def setUp(self):
        super().setUp()
        self.her = User.objects.create_user("partner", password="pw-test-123456",
                                            first_name="Sam")
        self.her_bank = Account.objects.create(name="KBank", currency="THB", owner=self.her,
                                               visibility=Account.PERSONAL)
        self.secret = Account.objects.create(name="Secret", currency="EUR", owner=self.me,
                                             visibility=Account.HIDDEN)
        self.coffee = self.tx(self.fineco, "-3")

    def test_panel_and_page(self):
        url = reverse("transaction_detail", args=[self.coffee.pk])
        panel = self.client.get(url, {"panel": "1"})
        self.assertContains(panel, "txd-list")
        self.assertNotContains(panel, "<html")
        self.assertContains(panel, reverse("transaction_edit", args=[self.coffee.pk]))
        self.assertContains(self.client.get(url), "<html")
        self.assertContains(self.client.get(reverse("transactions")), "tx-open")

    def test_partner_sees_read_only_and_never_hidden(self):
        mine_hidden = self.tx(self.secret, "-9")
        self.client.login(username="partner", password="pw-test-123456")
        resp = self.client.get(reverse("transaction_detail", args=[self.coffee.pk]))
        self.assertContains(resp, "Read-only")
        self.assertNotContains(resp, reverse("transaction_edit", args=[self.coffee.pk]))
        self.assertEqual(self.client.get(
            reverse("transaction_detail", args=[mine_hidden.pk])).status_code, 404)

    def test_who_spent_it_defaults_to_the_owner_and_can_change(self):
        self.assertEqual(self.coffee.spender, self.me)
        on_her_card = self.tx(self.her_bank, "-100")
        self.assertEqual(on_her_card.spender, self.her)
        form = {"direction": "out", "amount_abs": "3", "date": str(self.coffee.date),
                "account": self.fineco.pk, "description": "coffee", "category": "",
                "original_currency": "EUR", "note": ""}
        self.client.post(reverse("transaction_edit", args=[self.coffee.pk]),
                         {**form, "who": f"u{self.her.pk}"})
        self.coffee.refresh_from_db()
        self.assertEqual(self.coffee.spender, self.her)
        self.client.post(reverse("transaction_edit", args=[self.coffee.pk]),
                         {**form, "who": "shared"})
        self.coffee.refresh_from_db()
        self.assertTrue(self.coffee.shared_expense)
        self.assertIsNone(self.coffee.spender)
        self.client.post(reverse("transaction_edit", args=[self.coffee.pk]),
                         {**form, "who": f"u{self.me.pk}"})      # = owner: back to default
        self.coffee.refresh_from_db()
        self.assertEqual((self.coffee.spent_by_id, self.coffee.shared_expense), (None, False))

    def test_filter_by_who(self):
        mine_on_her_card = self.tx(self.her_bank, "-50")
        mine_on_her_card.spent_by = self.me
        mine_on_her_card.save()
        shared = self.tx(self.fineco, "-20")
        shared.shared_expense = True
        shared.save()
        page = self.client.get(reverse("transactions"), {"who": f"u{self.me.pk}"}).context["page"]
        self.assertEqual({t.pk for t in page}, {self.coffee.pk, mine_on_her_card.pk})
        page = self.client.get(reverse("transactions"), {"who": "shared"}).context["page"]
        self.assertEqual([t.pk for t in page], [shared.pk])

    def test_overview_has_no_total(self):
        self.assertNotContains(self.client.get(reverse("home")), 'class="big amount"')


class PanelScriptOrderTests(Base):
    def test_panel_comes_before_the_script(self):
        html = self.client.get(reverse("transactions")).content.decode()
        self.assertLess(html.index('id="tx-panel"'), html.index("js/app."))
