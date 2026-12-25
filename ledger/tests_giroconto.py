"""One transfer category (Banks › Giroconto), and the merge of the old two."""

import importlib
from datetime import date
from decimal import Decimal as D

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase

from . import transfers
from .models import Account, Budget, Category, Rule, Transaction

User = get_user_model()
merge = importlib.import_module("ledger.migrations.0038_one_transfer_category").merge


class GirocontoTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.a = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        self.b = Account.objects.create(name="Hype", currency="EUR", owner=self.me)
        self.banks = Category.objects.create(name_en="Banks")

    def tx(self, account, amount, category=None):
        return Transaction.objects.create(account=account, date=date(2026, 11, 3), amount=D(amount),
                                          original_amount=D(amount), original_currency="EUR",
                                          category=category, created_by=self.me)

    def test_linking_uses_the_existing_transfer_category(self):
        sheets = Category.objects.create(parent=self.banks, name_en="Movement",
                                         name_it="Trasferimenti", is_internal_transfer=True,
                                         counts_as_spending=False)
        out, inn = self.tx(self.a, "-100"), self.tx(self.b, "100")
        transfers.link(self.me, out, inn)
        out.refresh_from_db()
        self.assertEqual(out.category, sheets)
        self.assertEqual(Category.objects.filter(is_internal_transfer=True).count(), 1)

    def test_created_when_missing(self):
        cat = transfers.transfer_category()
        self.assertEqual((cat.parent, cat.name_it, cat.is_internal_transfer, cat.counts_as_spending),
                         (self.banks, "Giroconto", True, False))
        self.assertEqual(transfers.transfer_category(), cat)

    def test_the_migration_merges_the_two(self):
        sheets = Category.objects.create(parent=self.banks, name_en="Movement",
                                         name_it="Trasferimenti", is_internal_transfer=True,
                                         counts_as_spending=False)
        app = Category.objects.create(parent=self.banks, name_en="Between own accounts",
                                      name_it="Giroconto tra conti propri",
                                      is_internal_transfer=True, counts_as_spending=False)
        fees = Category.objects.create(parent=self.banks, name_en="Fees")
        t1, t2, t3 = self.tx(self.a, "-1", sheets), self.tx(self.a, "-2", app), self.tx(self.a, "-3", fees)
        rule = Rule.objects.create(pattern="REMITLY", category=app)
        Budget.objects.create(category=app, amount=D("1"), currency="EUR", created_by=self.me)
        merge(apps, None)
        self.assertFalse(Category.objects.filter(pk=app.pk).exists())
        sheets.refresh_from_db()
        self.assertEqual((sheets.name_en, sheets.name_it), ("Transfer between own accounts",
                                                            "Giroconto"))
        for t in (t1, t2):
            t.refresh_from_db()
            self.assertEqual(t.category, sheets)
        t3.refresh_from_db()
        self.assertEqual(t3.category, fees)
        self.assertEqual(Budget.objects.get().category, sheets)
        rule.refresh_from_db()
        self.assertEqual(rule.category, sheets)
        merge(apps, None)                     # running it again changes nothing
        self.assertEqual(Category.objects.filter(is_internal_transfer=True).count(), 1)


class OperationDateTests(TestCase):
    """Fineco books a card payment (Remitly) days after it was made; the
    receiving bank has the money first. The pair uses the operation date."""

    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.a = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        self.b = Account.objects.create(name="Hype", currency="EUR", owner=self.me)

    def tx(self, account, day, amount, text=""):
        return Transaction.objects.create(account=account, date=day, amount=D(amount),
                                          original_amount=D(amount), original_currency="EUR",
                                          bank_description=text, created_by=self.me)

    def test_moved_on(self):
        t = self.tx(self.a, date(2026, 7, 20), "-10", "Remitly Cork Ie Carta N. ***** 222 Data Operazione 16/07/26")
        self.assertEqual(transfers.moved_on(t), date(2026, 7, 16))
        t2 = self.tx(self.a, date(2026, 7, 20), "-10", "Bonifico")
        self.assertEqual(transfers.moved_on(t2), date(2026, 7, 20))
        # Too far back, or after the booking date: not trusted.
        t3 = self.tx(self.a, date(2026, 7, 20), "-10", "X Data operazione 01/05/26")
        t4 = self.tx(self.a, date(2026, 7, 20), "-10", "X Data operazione 25/07/26")
        self.assertEqual(transfers.moved_on(t3), date(2026, 7, 20))
        self.assertEqual(transfers.moved_on(t4), date(2026, 7, 20))

    def test_received_before_the_booking_is_suggested(self):
        out = self.tx(self.a, date(2026, 7, 20), "-450.00",
                      "Remitly Cork Ie Carta N. ***** 222 Data Operazione 16/07/26")
        inn = self.tx(self.b, date(2026, 7, 16), "450.00", "Remitly transfer")
        found = transfers.find_candidates(self.me)
        self.assertEqual([(c.out_tx, c.in_tx, c.days) for c in found], [(out, inn, 0)])
        # Since a date: the in leg four days before the booking is still seen.
        self.assertEqual(len(transfers.find_candidates(self.me, since=date(2026, 7, 18))), 1)


class UnlinkTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.a = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        self.b = Account.objects.create(name="Hype", currency="EUR", owner=self.me)

    def pair(self, source):
        cat = transfers.transfer_category()
        legs = [Transaction.objects.create(account=acc, date=date(2023, 5, 1), amount=D(n),
                                           original_amount=D(n), original_currency="EUR",
                                           category=cat, source=source, created_by=self.me)
                for acc, n in ((self.a, "-50"), (self.b, "50"))]
        Transaction.objects.filter(pk=legs[0].pk).update(transfer_peer=legs[1])
        Transaction.objects.filter(pk=legs[1].pk).update(transfer_peer=legs[0])
        legs[0].refresh_from_db()
        return legs

    def test_sheets_rows_keep_giroconto(self):
        out, inn = self.pair("sheets:fineco:2023-05-01:-50:1")
        transfers.unlink(self.me, out)
        out.refresh_from_db(); inn.refresh_from_db()
        self.assertEqual((out.transfer_peer, out.category), (None, transfers.transfer_category()))

    def test_app_links_go_back_to_review(self):
        out, inn = self.pair("")
        transfers.unlink(self.me, out)
        out.refresh_from_db()
        self.assertEqual((out.transfer_peer, out.category), (None, None))


class ManualLinkTests(TestCase):
    """Linking two movements by hand from a movement's edit page."""

    def setUp(self):
        from .models import FxRate
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.other = User.objects.create_user("other", password="pw-test-123456")
        self.eur = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        self.thb = Account.objects.create(name="Bangkok Bank", currency="THB", owner=self.me)
        self.eur2 = Account.objects.create(name="Hype", currency="EUR", owner=self.me)
        self.hidden = Account.objects.create(name="Secret", currency="THB", owner=self.other,
                                             visibility=Account.HIDDEN)
        FxRate.objects.create(date=date(2026, 3, 1), base="EUR", quote="THB", rate=D("38"))

    def tx(self, account, day, amount, text="", category=None):
        return Transaction.objects.create(account=account, date=date(2026, 3, day), amount=D(amount),
                                          original_amount=D(amount),
                                          original_currency=account.currency,
                                          bank_description=text, category=category,
                                          created_by=account.owner)

    def test_options(self):
        out = self.tx(self.eur, 2, "-500", "Remitly")
        near = self.tx(self.thb, 12, "18000")          # 500 EUR = 19000 THB: -5.3%
        exact = self.tx(self.eur2, 20, "500", category=Category.objects.create(name_en="Salary"))
        far_amount = self.tx(self.thb, 3, "100")
        self.tx(self.thb, 25, "19000")                 # 23 days apart: too far
        self.tx(self.eur2, 3, "-500")                  # the same way
        self.tx(self.eur, 3, "500")                    # the same account
        self.tx(self.hidden, 3, "19000")               # another user's hidden account
        linked_a, linked_b = self.tx(self.eur2, 4, "-7"), self.tx(self.thb, 4, "500")
        transfers.link(self.me, linked_a, linked_b)
        found = transfers.manual_options(self.me, out)
        self.assertEqual([m.tx for m in found], [exact, near, far_amount])
        self.assertEqual((found[0].off, found[1].off, found[1].days), (D("0.0"), D("-5.3"), 10))
        self.assertEqual(transfers.manual_options(self.me, linked_a), [])

    def test_link_from_the_edit_page(self):
        out = self.tx(self.eur, 2, "-500", "Remitly")
        inn = self.tx(self.thb, 12, "18000")
        self.client.force_login(self.me)
        page = self.client.get(f"/transactions/{out.pk}/")
        self.assertContains(page, "Moved between own accounts?")
        self.assertEqual([m.tx for m in page.context["link_options"]], [inn])
        back = f"/transactions/{out.pk}/"
        r = self.client.post("/transfers/", {"action": "link", "out": out.pk, "in": inn.pk,
                                             "next": back})
        self.assertRedirects(r, back, fetch_redirect_response=False)
        out.refresh_from_db()
        inn.refresh_from_db()
        self.assertEqual((out.transfer_peer, inn.transfer_peer), (inn, out))
        self.assertEqual(out.category, transfers.transfer_category())
        page = self.client.get(back)
        self.assertNotContains(page, "Moved between own accounts?")
        self.assertContains(page, "Unlink")


class AddTransferTests(TestCase):
    """New transaction › Transfer: both movements at once, linked."""

    def setUp(self):
        from .models import FxRate
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.eur = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        self.eur2 = Account.objects.create(name="Hype", currency="EUR", owner=self.me)
        self.thb = Account.objects.create(name="Bangkok Bank", currency="THB", owner=self.me)
        self.hers = Account.objects.create(name="KBank", currency="THB", owner=self.her,
                                           visibility=Account.PERSONAL)
        FxRate.objects.create(date=date(2026, 12, 1), base="EUR", quote="THB", rate=D("38"))
        self.client.login(username="alex", password="pw-test-123456")

    def post(self, **fields):
        data = {"direction": "transfer", "amount": "500", "currency": "EUR",
                "account": self.eur.pk, "date": "2026-12-02", "description": ""}
        data.update(fields)
        return self.client.post("/add/", data)

    def legs(self):
        out = Transaction.objects.get(amount__lt=0)
        return out, out.transfer_peer

    def test_same_currency(self):
        self.assertEqual(self.post(to_account=self.eur2.pk).status_code, 302)
        out, inn = self.legs()
        self.assertEqual((out.account, out.amount, inn.account, inn.amount),
                         (self.eur, D("-500"), self.eur2, D("500")))
        self.assertEqual(inn.transfer_peer, out)
        cat = transfers.transfer_category()
        self.assertEqual((out.category, inn.category), (cat, cat))
        self.assertEqual((out.description, inn.description), ("→ Hype", "← Fineco"))
        self.assertFalse(inn.amount_is_estimated)

    def test_other_currency_received_or_estimated(self):
        self.post(to_account=self.thb.pk, received_amount="17000.50", description="Remitly")
        out, inn = self.legs()
        self.assertEqual((inn.amount, inn.amount_is_estimated, inn.description),
                         (D("17000.50"), False, "Remitly"))
        Transaction.objects.all().delete()
        self.post(to_account=self.thb.pk)
        out, inn = self.legs()
        self.assertEqual((inn.amount, inn.amount_is_estimated), (D("19000.00"), True))

    def test_sent_twice_is_saved_once(self):
        import uuid
        key = str(uuid.uuid4())
        self.post(to_account=self.eur2.pk, client_uuid=key)
        self.post(to_account=self.eur2.pk, client_uuid=key)
        self.assertEqual(Transaction.objects.count(), 2)

    def test_errors(self):
        r = self.post()
        self.assertEqual(r.status_code, 400)
        self.assertIn("to_account", r.context["form"].errors)
        r = self.post(to_account=self.eur.pk)
        self.assertIn("to_account", r.context["form"].errors)
        # Another user's personal account cannot be chosen.
        r = self.post(to_account=self.hers.pk)
        self.assertIn("to_account", r.context["form"].errors)
        self.assertEqual(Transaction.objects.count(), 0)

    def test_imports_match_both_legs(self):
        """Each side is still a hand-added entry the import can match."""
        self.post(to_account=self.eur2.pk)
        out, inn = self.legs()
        from .importing import _find_manual_match
        from types import SimpleNamespace
        line = SimpleNamespace(date=date(2026, 12, 3), amount=D("500"))
        self.assertEqual(_find_manual_match(self.eur2, line, set()), inn)
