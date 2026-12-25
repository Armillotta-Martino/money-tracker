"""AI categories for movements without one (guess.py), on Review."""

from datetime import date
from decimal import Decimal as D
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from . import guess
from .models import Account, Category, CategoryGuess, Transaction
from .tests_ai import GROQ, NONE

User = get_user_model()


@mock.patch.dict("os.environ", GROQ)
class GuessTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.me,
                                            visibility=Account.SHARED)
        food = Category.objects.create(name_en="Food")
        self.fuel_parent = Category.objects.create(name_en="Transportation")
        self.restaurants = Category.objects.create(name_en="Restaurants", parent=food)
        self.gas = Category.objects.create(name_en="Gas", parent=self.fuel_parent)
        self.pump = self.tx("-500", "Payment EDC/K SHOP/MYQR Paid for Ref X9007 ปตท.บางนา")
        self.friend = self.tx("-200", "Transfer Withdrawal K PLUS To X9016 MS. SOMEONE")
        self.tx("-120", "Payment K PLUS Paid for Ref X1 SUSHI BAR", self.restaurants, date(2026, 11, 1))
        self.client.login(username="alex", password="pw-test-123456")

    def tx(self, amount, bank, category=None, day=date(2026, 12, 10)):
        return Transaction.objects.create(
            account=self.kbank, date=day, amount=D(amount), original_amount=D(amount),
            original_currency="THB", bank_description=bank, category=category,
            created_by=self.me)

    def answer(self, system, user, schema, max_tokens=0, effort="low"):
        self.asked = (system, user)
        items = []
        for line in user.splitlines():
            n, _sep, text = line.partition(": ")
            if "ปตท" in text:
                items.append({"i": int(n), "category_id": self.gas.pk,
                              "description": "PTT petrol station", "sure": True})
            elif "SOMEONE" in text and "-50 " in text:  # a small one: street food
                items.append({"i": int(n), "category_id": self.restaurants.pk,
                              "description": "Someone", "sure": True})
            else:                                       # a private person: no idea
                items.append({"i": int(n), "category_id": None, "description": "", "sure": False})
        return {"items": items}

    def test_the_ai_files_what_it_can_and_nothing_changes_before_use(self):
        with mock.patch("ledger.ai.ask_json", side_effect=self.answer):
            out = StringIO()
            call_command("guess_categories", stdout=out)
        self.assertIn("2 movements read, 1 suggestions stored", out.getvalue())
        system, user = self.asked
        self.assertIn(f"{self.gas.pk}: Transportation › Gas", system)
        self.assertIn(f"-> {self.restaurants.pk}", system)          # an example of my choices
        self.assertIn("-500 THB | KBank | 2026-12-10", user)
        self.pump.refresh_from_db()
        self.assertIsNone(self.pump.category)                       # only a suggestion
        page = self.client.get(reverse("review"))
        self.assertContains(page, "AI suggestion")
        self.assertContains(page, "PTT petrol station")
        self.assertContains(page, f'name="use_guess" value="{self.pump.pk}"')
        # The friend: the AI could not tell; kept so it is not asked again.
        self.assertNotContains(page, "Ask the AI for")
        self.assertTrue(CategoryGuess.objects.filter(transaction=self.friend, category=None).exists())
        with mock.patch("ledger.ai.ask_json", side_effect=self.answer) as again:
            call_command("guess_categories", stdout=StringIO())
        again.assert_not_called()
        # Use: the category and, with no description of its own, the shop's name.
        self.client.post(reverse("review"), {"use_guess": self.pump.pk})
        self.pump.refresh_from_db()
        self.assertEqual((self.pump.category, self.pump.description), (self.gas, "PTT petrol station"))
        self.assertFalse(CategoryGuess.objects.filter(transaction=self.pump).exists())

    def test_use_all_of_the_page_and_rights(self):
        CategoryGuess.objects.create(transaction=self.pump, category=self.gas)
        CategoryGuess.objects.create(transaction=self.friend, category=self.restaurants)
        mine = Account.objects.create(name="Mine", currency="EUR", owner=self.me)
        hidden = Transaction.objects.create(account=mine, date=date(2026, 12, 1), amount=D("-5"),
                                            original_amount=D("-5"), original_currency="EUR",
                                            created_by=self.me)
        CategoryGuess.objects.create(transaction=hidden, category=self.gas)
        # She cannot use a suggestion on my personal account (she does not see it).
        self.her.is_staff = True
        self.her.save()
        self.client.force_login(self.her)
        self.client.post(reverse("review"), {"use_guess_all": "1", "ids_guess": f"{hidden.pk}"})
        hidden.refresh_from_db()
        self.assertIsNone(hidden.category)
        self.client.login(username="alex", password="pw-test-123456")
        self.client.post(reverse("review"), {"use_guess_all": "1",
                                             "ids_guess": f"{self.pump.pk},{self.friend.pk}"})
        self.pump.refresh_from_db()
        self.friend.refresh_from_db()
        self.assertEqual((self.pump.category, self.friend.category), (self.gas, self.restaurants))

    def test_ask_button_runs_in_the_background(self):
        with mock.patch("ledger.guess.make_later") as later:
            resp = self.client.post(reverse("review"), {"ask_ai": "1"}, follow=True)
        self.assertEqual({t.pk for t in later.call_args[0][0]}, {self.pump.pk, self.friend.pk})
        self.assertContains(resp, "The AI is reading 2 movements")

    def test_like_before_wins_and_linked_transfers_are_left_out(self):
        self.tx("-300", "Payment EDC/K SHOP/MYQR Paid for Ref X9007 ปตท.บางนา", self.restaurants,
                date(2026, 11, 5))                                  # filed before
        with mock.patch("ledger.ai.ask_json", side_effect=self.answer):
            n = guess.make(list(guess.waiting(Transaction.objects.all())))
        self.assertEqual(n, 0)                    # the pump has a "like before" answer instead

    @mock.patch.dict("os.environ", NONE)
    def test_without_an_ai_nothing_shows(self):
        page = self.client.get(reverse("review"))
        self.assertNotContains(page, "Ask the AI")
        out = StringIO()
        call_command("guess_categories", stdout=out)
        self.assertIn("No AI configured", out.getvalue())

    def test_a_transfer_to_a_person_is_never_sure(self):
        snack = self.tx("-50", "Transfer Withdrawal K PLUS To PromptPay X9 SOMEONE")
        with mock.patch("ledger.ai.ask_json", side_effect=self.answer):
            guess.make([snack])
        self.assertIn("never for a transfer to a person", self.asked[0])
        g = CategoryGuess.objects.get(transaction=snack)
        self.assertEqual((g.category, g.sure), (self.restaurants, False))
