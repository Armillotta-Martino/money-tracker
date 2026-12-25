"""Edit page: the Confirmed tick, and "apply to the others too" on Save."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Account, Category, Transaction

User = get_user_model()


class EditApplyTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.me,
                                            visibility=Account.SHARED)
        self.other = Account.objects.create(name="SCB", currency="THB", owner=self.me)
        food = Category.objects.create(name_en="Food")
        self.rest = Category.objects.create(name_en="Restaurants", parent=food)
        personal = Category.objects.create(name_en="Personal")
        self.shop = Category.objects.create(name_en="Shopping", parent=personal)
        self.client.login(username="alex", password="pw-test-123456")

    def bank(self, d, text="Payment EDC/K SHOP/MYQR Paid for Ref X9006 Garden Food Park",
             account=None, confirmed=False, category=None):
        return Transaction.objects.create(
            account=account or self.kbank, date=d, amount=D("-75"), original_amount=D("-75"),
            original_currency="THB", description=text, bank_description=text,
            category=category or self.shop, confirmed=confirmed, created_by=self.me)

    def save(self, tx, **extra):
        data = {"direction": "out", "amount_abs": "75", "date": tx.date.isoformat(),
                "account": tx.account_id, "description": "Garden Food Park",
                "category": self.rest.pk, "original_currency": "THB", "note": "", "who": "",
                "tags_text": "", **extra}
        return self.client.post(reverse("transaction_edit", args=[tx.pk]), data)

    def test_apply_to_the_unconfirmed_others_of_the_account(self):
        tx = self.bank(date(2026, 11, 1))
        wrong = self.bank(date(2026, 11, 2))
        checked = self.bank(date(2026, 11, 3), confirmed=True)          # checked by hand: left
        elsewhere = self.bank(date(2026, 11, 4), account=self.other)    # another account: left
        other_shop = self.bank(date(2026, 11, 5), text="Payment EDC/K SHOP/MYQR Paid for Ref X9008 Mr DIY")
        page = self.client.get(reverse("transaction_edit", args=[tx.pk])).content.decode()
        self.assertIn('name="apply_alike"', page)
        self.assertIn("other unconfirmed movement of this account", page)
        resp = self.save(tx, apply_alike="1")
        self.assertEqual(resp.status_code, 302)
        for t in (tx, wrong, checked, elsewhere, other_shop):
            t.refresh_from_db()
        self.assertEqual((wrong.category, wrong.description), (self.rest, "Garden Food Park"))
        self.assertEqual(checked.category, self.shop)
        self.assertEqual(elsewhere.category, self.shop)
        self.assertEqual(other_shop.category, self.shop)

    def test_without_the_tick_only_this_one(self):
        tx = self.bank(date(2026, 11, 1))
        wrong = self.bank(date(2026, 11, 2))
        self.save(tx)
        wrong.refresh_from_db()
        self.assertEqual(wrong.category, self.shop)

    def test_in_the_panel_the_list_is_told_to_reload(self):
        tx = self.bank(date(2026, 11, 1))
        self.bank(date(2026, 11, 2))
        resp = self.client.post(reverse("transaction_edit", args=[tx.pk]) + "?panel=1", {
            "direction": "out", "amount_abs": "75", "date": "2026-11-01", "account": tx.account_id,
            "description": "Garden Food Park", "category": self.rest.pk,
            "original_currency": "THB", "note": "", "who": "", "tags_text": "", "apply_alike": "1"})
        self.assertContains(resp, "others: 1")

    def test_payment_words_only_offer_nothing(self):
        tx = self.bank(date(2026, 11, 1), text="PMT. PROMPTPAY mPhone")
        self.bank(date(2026, 11, 2), text="PMT. PROMPTPAY mPhone")
        page = self.client.get(reverse("transaction_edit", args=[tx.pk])).content.decode()
        self.assertNotIn('name="apply_alike"', page)

    def test_confirm_and_unconfirm_from_the_edit_page(self):
        tx = self.bank(date(2026, 11, 1))
        self.assertContains(self.client.get(reverse("transaction_edit", args=[tx.pk])),
                            'name="checked"')
        self.save(tx, checked="on")
        tx.refresh_from_db()
        self.assertTrue(tx.confirmed)
        self.assertIsNotNone(tx.confirmed_at)
        self.save(tx)                                        # box left empty: back to "to check"
        tx.refresh_from_db()
        self.assertFalse(tx.confirmed)
        self.assertIsNone(tx.confirmed_at)

    def test_only_the_admin_sees_the_tick(self):
        tx = self.bank(date(2026, 11, 1), confirmed=True)
        self.client.login(username="partner", password="pw-test-123456")
        resp = self.client.get(reverse("transaction_edit", args=[tx.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'name="checked"')
        self.save(tx)                                        # her Save never unconfirms it
        tx.refresh_from_db()
        self.assertTrue(tx.confirmed)


class PaymentWordsTests(TestCase):
    """Bank texts that only say how the money moved never make movements alike."""

    def test_generic_texts_name_no_payee(self):
        from .suggest import names_payee, text_key
        for text in ("TRF FR OTH BK mPhone", "Prelevamento Carta N ***** 444 Data operazione: 6/7/2025",
                     "Payment - QR P... MOBILE KASIKORNBANK PUBLIC COM... To Acc No. : X",
                     "Transfer Withd Mobile Transfer to e-Wallet"):
            self.assertFalse(names_payee(text_key(text)), text)
        self.assertTrue(names_payee(text_key("Payment EDC/K SHOP/MYQR Paid for Ref X9006 Garden")))


class ReviewFindingsTests(EditApplyTests):
    """Fixes from the December code review."""

    def test_a_description_typed_by_hand_on_the_others_stays(self):
        tx = self.bank(date(2026, 11, 1))
        plain = self.bank(date(2026, 11, 2))                 # only the bank text: gets it
        typed = self.bank(date(2026, 11, 3))
        Transaction.objects.filter(pk=typed.pk).update(description="Dinner with Anna")
        self.save(tx, apply_alike="1")
        plain.refresh_from_db()
        typed.refresh_from_db()
        self.assertEqual(plain.description, "Garden Food Park")
        self.assertEqual((typed.description, typed.category), ("Dinner with Anna", self.rest))

    def test_a_category_removed_is_removed_from_the_others(self):
        tx = self.bank(date(2026, 11, 1))
        other = self.bank(date(2026, 11, 2))
        self.save(tx, category="", apply_alike="1")
        other.refresh_from_db()
        self.assertIsNone(other.category)

    def test_moved_to_another_account_leaves_the_old_ones(self):
        tx = self.bank(date(2026, 11, 1))
        other = self.bank(date(2026, 11, 2))
        self.save(tx, account=self.other.pk, apply_alike="1")
        other.refresh_from_db()
        self.assertEqual(other.category, self.shop)

    def test_category_only_saves_ask_no_translation(self):
        from unittest import mock
        tx = self.bank(date(2026, 11, 1))
        self.bank(date(2026, 11, 2))
        with mock.patch("ledger.translate.enabled", return_value=True), \
                mock.patch("ledger.translate.ensure_later") as later:
            from . import suggest
            tx.category = self.rest
            self.assertEqual(suggest.apply_to_alike(tx, suggest.alike_to_check(tx)), 1)
            later.assert_not_called()
            tx.description = "Garden"
            tx.save(update_fields=["description"])
            later.assert_called_once()

    def test_qr_cut_only_drops_a_stand_code(self):
        from .suggest import text_key
        self.assertNotEqual(text_key("Payment K PLUS Paid for Ref X1111 Ksher QR NOODLE SHOP"),
                            text_key("Payment K PLUS Paid for Ref X2222 Ksher QR PHARMACY"))
        self.assertEqual(text_key("Payment K PLUS Paid for Ref X9002 Ksher_BC CAR WASH QR 11-22-3.V-AB_CD-100MF"),
                         text_key("Payment K PLUS Paid for Ref X9003 Ksher_BC CAR WASH QR"))


class BulkApplyTests(EditApplyTests):
    """Review: one Apply for category, who spent it and tag."""

    def post(self, **data):
        return self.client.post(reverse("review"), {"bulk_apply": "1", **data}, follow=True)

    def test_all_three_at_once_with_one_message(self):
        a, b = self.bank(date(2026, 11, 1)), self.bank(date(2026, 11, 2))
        resp = self.post(pick=[a.pk, b.pk], bulk_category=self.rest.pk, bulk_who="shared",
                         bulk_tag="Chiangmai")
        for t in (a, b):
            t.refresh_from_db()
            self.assertEqual((t.category, t.shared_expense), (self.rest, True))
            self.assertEqual([x.name for x in t.tags.all()], ["Chiangmai"])
        texts = [str(m) for m in resp.context["messages"]]
        self.assertEqual(len(texts), 1)
        self.assertIn("category of 2 movements", texts[0])
        self.assertIn("tag on 2 movements", texts[0])

    def test_only_what_is_chosen_changes(self):
        a = self.bank(date(2026, 11, 1))
        self.post(pick=[a.pk], bulk_who="shared", bulk_category="", bulk_tag=" ")
        a.refresh_from_db()
        self.assertEqual((a.category, a.shared_expense), (self.shop, True))
        self.assertFalse(a.tags.exists())

    def test_nothing_chosen_or_nothing_ticked(self):
        a = self.bank(date(2026, 11, 1))
        resp = self.post(pick=[a.pk])
        self.assertIn("Choose a category", str(list(resp.context["messages"])[0]))
        resp = self.post(bulk_category=self.rest.pk)
        self.assertIn("Tick some movements", str(list(resp.context["messages"])[0]))
        a.refresh_from_db()
        self.assertEqual(a.category, self.shop)

    def test_the_bar_has_one_apply_button(self):
        self.bank(date(2026, 11, 1))
        page = self.client.get(reverse("review")).content.decode()
        self.assertIn('name="bulk_apply"', page)
        for old in ('name="set_category"', 'name="set_who"', 'name="add_tag"'):
            self.assertNotIn(old, page)


class UnifyTests(EditApplyTests):
    """"Make them all the same": every other one of the account with the same
    bank text, confirmed ones too, gets this one's description, category, who
    spent it and (the admin's) Confirmed."""

    def test_all_of_them_become_the_same(self):
        tx = self.bank(date(2026, 11, 1))
        plain = self.bank(date(2026, 11, 2))
        typed = self.bank(date(2026, 11, 3), confirmed=True)
        Transaction.objects.filter(pk=typed.pk).update(description="Movimento – da KBank")
        elsewhere = self.bank(date(2026, 11, 4), account=self.other)
        other_shop = self.bank(date(2026, 11, 5), text="Payment EDC/K SHOP/MYQR Paid for Ref X9008 Mr DIY")
        page = self.client.get(reverse("transaction_edit", args=[tx.pk])).content.decode()
        self.assertIn('name="unify_alike"', page)
        self.assertIn("Make all 2 other movements", page)
        resp = self.save(tx, unify_alike="1", apply_alike="1", who="shared", checked="on")
        self.assertEqual(resp.status_code, 302)
        for t in (tx, plain, typed, elsewhere, other_shop):
            t.refresh_from_db()
        for t in (plain, typed):
            self.assertEqual((t.description, t.category, t.shared_expense, t.confirmed),
                             ("Garden Food Park", self.rest, True, True))
        self.assertIsNotNone(plain.confirmed_at)                      # confirmed now
        self.assertEqual(elsewhere.category, self.shop)               # another account
        self.assertEqual(other_shop.category, self.shop)              # another shop

    def test_unticking_confirmed_unconfirms_them(self):
        tx = self.bank(date(2026, 11, 1), confirmed=True)
        done = self.bank(date(2026, 11, 2), confirmed=True)
        self.save(tx, unify_alike="1")                                 # Confirmed not ticked
        done.refresh_from_db()
        self.assertFalse(done.confirmed)
        self.assertIsNone(done.confirmed_at)

    def test_no_description_of_its_own_clears_theirs(self):
        tx = self.bank(date(2026, 11, 1))
        typed = self.bank(date(2026, 11, 2))
        Transaction.objects.filter(pk=typed.pk).update(description="Giroconto")
        text = tx.bank_description
        self.save(tx, unify_alike="1", description=text)
        typed.refresh_from_db()
        from .importing import short_description
        self.assertEqual(typed.description, short_description(text))

    def test_not_the_admin_leaves_confirmed_alone(self):
        tx = self.bank(date(2026, 11, 1))
        done = self.bank(date(2026, 11, 2), confirmed=True)
        self.client.login(username="partner", password="pw-test-123456")
        page = self.client.get(reverse("transaction_edit", args=[tx.pk])).content.decode()
        self.assertIn("description, category and who spent it", page)
        self.save(tx, unify_alike="1")
        done.refresh_from_db()
        self.assertEqual((done.category, done.confirmed), (self.rest, True))
