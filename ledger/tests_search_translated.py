"""The search box of Movements and Review also looks in the translations:
the list shows them, so what is read there can be searched."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Account, TextTranslation, Transaction
from .translate import text_hash

User = get_user_model()
THAI = "Payment EDC/K SHOP/MYQR Paid for Ref X9009 แม็คโคร เชียงใหม่"


class SearchTranslatedTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.me)
        self.thai = self.make(bank=THAI)
        self.latin = self.make(bank="MAKRO CHIANGMAI")
        self.note = self.make(bank="Transfer to X9001", note="ซื้อของที่แม็คโคร")
        self.other = self.make(bank="Garden Food Park")
        TextTranslation.objects.create(source_hash=text_hash(THAI), source_lang="th",
                                       target="en", text="... Makro Chiangmai", engine="groq:x")
        TextTranslation.objects.create(source_hash=text_hash("ซื้อของที่แม็คโคร"),
                                       source_lang="th", target="it",
                                       text="Spesa da Makro", engine="groq:x")
        self.client.login(username="alex", password="pw-test-123456")

    def make(self, bank, note=""):
        return Transaction.objects.create(
            account=self.kbank, date=date(2026, 12, 1), amount=D("-100"),
            original_amount=D("-100"), original_currency="THB", bank_description=bank,
            note=note, created_by=self.me)

    def found(self, page, q):
        response = self.client.get(reverse(page), {"q": q})
        self.assertEqual(response.status_code, 200)
        rows = response.context["page"].object_list
        return {t.pk for t in rows}

    def test_latin_word_finds_the_thai_ones_by_their_translation(self):
        for page in ("transactions", "review"):
            self.assertEqual(self.found(page, "makro"),
                             {self.thai.pk, self.latin.pk, self.note.pk}, page)

    def test_thai_word_still_finds_the_thai_text(self):
        self.assertEqual(self.found("transactions", "แม็คโคร"), {self.thai.pk, self.note.pk})

    def test_no_translation_match_changes_nothing(self):
        self.assertEqual(self.found("transactions", "garden"), {self.other.pk})
        self.assertEqual(self.found("transactions", "nothing like this"), set())
