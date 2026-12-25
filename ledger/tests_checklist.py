"""The monthly checklist: expected payments and statements to import."""

from datetime import date, datetime
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import checklist
from .models import Account, Category, ExpectedPayment, ImportBatch, Transaction

User = get_user_model()


class ChecklistTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.kbank = Account.objects.create(name="KBank", currency="THB", owner=self.her,
                                            visibility=Account.SHARED)
        self.mine = Account.objects.create(name="Fineco", currency="EUR", owner=self.me,
                                           visibility=Account.HIDDEN)
        home = Category.objects.create(name_en="Home")
        self.rent_cat = Category.objects.create(name_en="Rent", parent=home)
        self.rent = ExpectedPayment.objects.create(
            name="Rent", account=self.kbank, amount=D("15000"), due_day=16,
            match_text="SOMCHAI", start=date(2026, 10, 1), created_by=self.me)

    def tx(self, account, d, amount, text="", category=None, imported=False):
        batch = None
        if imported:
            batch = ImportBatch.objects.create(account=account, parser="kbank_pdf", filename="x.pdf",
                                               file_sha256=f"{d}{amount}", status="confirmed",
                                               period_end=d, created_by=self.me)
        return Transaction.objects.create(account=account, date=d, amount=D(amount),
                                          original_amount=D(amount), original_currency="THB",
                                          bank_description=text, category=category,
                                          import_batch=batch, created_by=account.owner)

    def state(self, month, today):
        return checklist.payment_status(self.rent, month, today).state

    def test_paid_when_the_movement_is_there(self):
        self.tx(self.kbank, date(2026, 12, 14), "-15000", "Transfer to SOMCHAI J.", imported=True)
        s = checklist.payment_status(self.rent, date(2026, 12, 1), date(2026, 12, 20))
        self.assertEqual((s.state, s.movement.date), (checklist.PAID, date(2026, 12, 14)))

    def test_upcoming_waiting_and_late(self):
        dec = date(2026, 12, 1)
        self.assertEqual(self.state(dec, date(2026, 12, 10)), checklist.UPCOMING)
        # After the 16th, but the statement only goes to the 10th: cannot know yet.
        self.tx(self.kbank, date(2026, 12, 10), "-80", "PMT. PROMPTPAY", imported=True)
        self.assertEqual(self.state(dec, date(2026, 12, 20)), checklist.WAITING)
        # Imported past the 16th and still nothing: red.
        self.tx(self.kbank, date(2026, 12, 18), "-80", "PMT. PROMPTPAY", imported=True)
        self.assertEqual(self.state(dec, date(2026, 12, 20)), checklist.LATE)

    def test_different_amount_and_tolerance(self):
        self.tx(self.kbank, date(2026, 11, 15), "-16000", "Transfer to SOMCHAI", imported=True)
        self.assertEqual(self.state(date(2026, 11, 1), date(2026, 12, 2)), checklist.PAID)  # 6.7%
        self.rent.tolerance = 5
        self.assertEqual(self.state(date(2026, 11, 1), date(2026, 12, 2)), checklist.DIFFERENT)
        self.rent.match_text = ""                          # amount only: nothing found
        self.tx(self.kbank, date(2026, 11, 30), "-10", "FEE", imported=True)
        self.assertEqual(self.state(date(2026, 11, 1), date(2026, 12, 2)), checklist.LATE)

    def test_category_match_and_money_in(self):
        salary = ExpectedPayment.objects.create(
            name="Salary", account=self.mine, direction=ExpectedPayment.IN, amount=D("3200"),
            due_day=31, category=self.rent_cat.parent, created_by=self.me)
        Transaction.objects.create(account=self.mine, date=date(2026, 11, 23), amount=D("3202"),
                                   original_amount=D("3202"), original_currency="EUR",
                                   category=self.rent_cat, created_by=self.me)
        s = checklist.payment_status(salary, date(2026, 11, 1), date(2026, 12, 2))
        self.assertEqual(s.state, checklist.PAID)
        self.assertEqual(s.due, date(2026, 11, 30))        # day 31 in a 30-day month

    def test_from_and_until(self):
        self.rent.end = date(2026, 11, 1)
        self.rent.save()
        new = ExpectedPayment.objects.create(name="Rent, new house", account=self.kbank,
                                             amount=D("18000"), due_day=5, start=date(2026, 12, 1),
                                             created_by=self.me)
        names = lambda m: [s.payment.name for s in checklist.payments(self.me, m, date(2026, 12, 2))]
        self.assertEqual(names(date(2026, 11, 1)), ["Rent"])
        self.assertEqual(names(date(2026, 12, 1)), [new.name])
        self.assertEqual(names(date(2026, 9, 1)), [])

    def test_files_to_import(self):
        self.kbank.statement_every = Account.MONTH
        self.kbank.save()
        self.tx(self.kbank, date(2026, 10, 31), "-10", imported=True)
        today = date(2026, 12, 2)
        [f] = checklist.files(self.me, today)
        self.assertEqual((f.state, f.months, f.due), (checklist.MISSING, [date(2026, 11, 1)],
                                                     date(2026, 11, 30)))
        self.assertEqual(f.file_label, "KBank – statement (PDF)")
        self.tx(self.kbank, date(2026, 11, 30), "-10", imported=True)
        self.assertEqual(checklist.files(self.me, today)[0].state, checklist.OK)
        self.assertEqual(checklist.period_due(Account.QUARTER, today), date(2026, 9, 30))
        self.assertEqual(checklist.period_due(Account.YEAR, today), date(2025, 12, 31))

    def test_hidden_accounts_stay_hidden(self):
        ExpectedPayment.objects.create(name="Secret", account=self.mine, amount=D("1"),
                                       due_day=1, created_by=self.me)
        self.mine.statement_every = Account.MONTH
        self.mine.save()
        self.client.login(username="partner", password="pw-test-123456")
        page = self.client.get(reverse("checklist"))
        self.assertContains(page, "Rent")
        self.assertNotContains(page, "Secret")
        self.assertNotContains(page, "Fineco")

    def test_pages(self):
        self.client.login(username="partner", password="pw-test-123456")
        resp = self.client.post(reverse("expected_new"), {
            "name": "Internet", "account": self.kbank.pk, "direction": "out", "amount": "599",
            "due_day": "20", "match_text": "", "category": "", "tolerance": "10",
            "start": "2026-12", "end": ""})
        self.assertRedirects(resp, reverse("checklist"), fetch_redirect_response=False)
        net = ExpectedPayment.objects.get(name="Internet")
        self.assertEqual(net.start, date(2026, 12, 1))
        bad = self.client.post(reverse("expected_new"), {
            "name": "X", "account": self.kbank.pk, "direction": "out", "amount": "1",
            "due_day": "40", "tolerance": "10", "start": "2026-12", "end": "2026-10"})
        self.assertEqual(bad.status_code, 200)
        self.assertTrue(bad.context["form"].errors.keys() >= {"due_day", "end"})
        self.client.post(reverse("expected_edit", args=[net.pk]), {"delete": "1"})
        self.assertFalse(ExpectedPayment.objects.filter(name="Internet").exists())
        # Months can be browsed.
        self.assertContains(self.client.get(reverse("checklist") + "?month=2026-11"), "Rent")

    def test_overview_card(self):
        """The Overview shows this month's planned payments, not the statements."""
        self.client.login(username="alex", password="pw-test-123456")
        self.mine.statement_every = Account.MONTH
        self.mine.save()
        resp = self.client.get(reverse("home"))
        self.assertContains(resp, "Planned payments this month")
        self.assertEqual([s.payment for s in resp.context["payments"]], [self.rent])
        ExpectedPayment.objects.all().delete()
        resp = self.client.get(reverse("home"))
        self.assertNotContains(resp, "Planned payments this month")

    def test_tick_a_payment_by_hand(self):
        dec, today = date(2026, 12, 1), date(2026, 12, 20)
        self.tx(self.kbank, date(2026, 12, 18), "-80", "PMT. PROMPTPAY", imported=True)
        self.assertEqual(self.state(dec, today), checklist.LATE)
        self.client.login(username="partner", password="pw-test-123456")
        self.client.post(reverse("checklist"), {"action": "tick_payment", "pk": self.rent.pk,
                                                "day": "2026-12-01", "next": "/"})
        self.rent.refresh_from_db()
        s = checklist.payment_status(self.rent, dec, today)
        self.assertEqual(s.state, checklist.TICKED)
        self.assertTrue(s.done)
        # Only that month.
        self.assertNotEqual(self.state(date(2027, 1, 1), date(2027, 1, 20)), checklist.TICKED)
        # The movement found later wins.
        self.tx(self.kbank, date(2026, 12, 19), "-15000", "SOMCHAI", imported=True)
        self.assertEqual(self.state(dec, today), checklist.PAID)
        self.client.post(reverse("checklist"), {"action": "untick_payment", "pk": self.rent.pk,
                                                "day": "2026-12-01", "next": "/"})
        self.assertFalse(self.rent.ticks.exists())

    def test_nothing_to_import(self):
        self.mine.statement_every = Account.MONTH
        self.mine.save()
        self.tx(self.mine, date(2026, 8, 31), "-5", imported=True)
        today = date(2026, 12, 3)
        f = next(f for f in checklist.files(self.me, today) if f.account == self.mine)
        self.assertEqual((f.state, len(f.months)), (checklist.MISSING, 3))
        self.client.login(username="alex", password="pw-test-123456")
        self.client.post(reverse("checklist"), {"action": "tick_account", "pk": self.mine.pk,
                                                "day": f.due.isoformat(), "next": "/"})
        f = next(f for f in checklist.files(self.me, today) if f.account == self.mine)
        self.assertEqual((f.state, f.ticked_until, f.imported_until),
                         (checklist.OK, date(2026, 11, 30), date(2026, 8, 31)))
        # Next month it is missing again, from December only.
        f = next(f for f in checklist.files(self.me, date(2027, 1, 5)) if f.account == self.mine)
        self.assertEqual(f.months, [date(2026, 12, 1)])
        self.client.post(reverse("checklist"), {"action": "untick_account", "pk": self.mine.pk,
                                                "next": "/"})
        f = next(f for f in checklist.files(self.me, today) if f.account == self.mine)
        self.assertEqual(f.state, checklist.MISSING)

    def test_not_this_one(self):
        dec, today = date(2026, 12, 1), date(2026, 12, 20)
        wrong = self.tx(self.kbank, date(2026, 12, 3), "-15000", "SOMCHAI deposit back",
                        imported=True)
        right = self.tx(self.kbank, date(2026, 12, 14), "-15200", "SOMCHAI rent", imported=True)
        self.assertEqual(checklist.payment_status(self.rent, dec, today).movement, wrong)
        self.client.login(username="partner", password="pw-test-123456")
        page = self.client.get(reverse("checklist") + "?month=2026-12")
        self.assertContains(page, 'value="not_this"')
        self.client.post(reverse("checklist"), {"action": "not_this", "pk": self.rent.pk,
                                                "movement": wrong.pk, "day": "2026-12-01",
                                                "next": "/"})
        s = checklist.payment_status(self.rent, dec, today)
        self.assertEqual((s.state, s.movement, s.set_aside), (checklist.PAID, right, [wrong]))
        # Only this payment and only that movement: the other months do not change.
        self.assertEqual(list(self.rent.not_matches.all()), [wrong])
        page = self.client.get(reverse("checklist") + "?month=2026-12")
        self.assertContains(page, 'value="take_back"')
        # Not the right one either: nothing left (statement only to the 14th).
        self.client.post(reverse("checklist"), {"action": "not_this", "pk": self.rent.pk,
                                                "movement": right.pk, "day": "2026-12-01"})
        self.assertEqual(self.state(dec, today), checklist.WAITING)
        self.client.post(reverse("checklist"), {"action": "take_back", "pk": self.rent.pk,
                                                "day": "2026-12-01"})
        self.assertFalse(self.rent.not_matches.exists())
        self.assertEqual(checklist.payment_status(self.rent, dec, today).movement, wrong)

    def test_not_this_one_rights(self):
        other = self.tx(self.mine, date(2026, 12, 3), "-15000", "SOMCHAI")
        self.client.login(username="partner", password="pw-test-123456")
        r = self.client.post(reverse("checklist"), {"action": "not_this", "pk": self.rent.pk,
                                                    "movement": other.pk, "day": "2026-12-01"})
        self.assertEqual(r.status_code, 404)           # a movement of another account
        self.assertFalse(self.rent.not_matches.exists())

    def test_tick_rights(self):
        """The other user cannot tick my hidden account (not even see it)."""
        self.client.login(username="partner", password="pw-test-123456")
        r = self.client.post(reverse("checklist"), {"action": "tick_account", "pk": self.mine.pk,
                                                    "day": "2026-11-30"})
        self.assertEqual(r.status_code, 404)
        self.assertFalse(self.mine.checklist_ticks.exists())


class OverviewMoneyTests(TestCase):
    """The top of the Overview: all money in and all money out of the month."""

    def test_money_in_and_out(self):
        from ledger import reports, transfers
        me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        a = Account.objects.create(name="Fineco", currency="EUR", owner=me)
        b = Account.objects.create(name="Hype", currency="EUR", owner=me)
        fun = Category.objects.create(name_en="Fun", counts_as_spending=True)
        trading = Category.objects.create(name_en="Trading", is_trading=True)

        def tx(account, amount, category=None):
            return Transaction.objects.create(account=account, date=date(2026, 12, 2),
                                              amount=D(amount), original_amount=D(amount),
                                              original_currency="EUR", category=category,
                                              created_by=me)
        tx(a, "-32.77", fun)
        tx(a, "178.26", fun)                 # a refund
        tx(a, "100", trading)                # left out
        out, inn = tx(a, "-3000"), tx(b, "3000")
        transfers.link(me, out, inn)         # left out
        s = reports.summarize(me, date(2026, 12, 1), date(2026, 12, 31), "EUR")
        self.assertEqual((s.money_in, s.money_out), (D("178.26"), D("32.77")))
        self.assertEqual(s.spending, D("-145.49"))     # spending minus refunds, as before


class ReportsMonthTests(TestCase):
    """Reports › a month: the categories add up to the month's income and
    spending (a salary does not hide the taxes of the same category)."""

    def test_categories_add_up(self):
        me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        a = Account.objects.create(name="Fineco", currency="EUR", owner=me)
        work = Category.objects.create(name_en="Work")
        salary = Category.objects.create(name_en="Salary", parent=work)
        taxes = Category.objects.create(name_en="Taxes", parent=work, counts_as_spending=True)
        fun = Category.objects.create(name_en="Fun")
        trip = Category.objects.create(name_en="Trip", parent=fun, counts_as_spending=True)
        drone = Category.objects.create(name_en="Drone", parent=fun, counts_as_spending=True)

        def tx(amount, category=None):
            Transaction.objects.create(account=a, date=date(2026, 9, 10), amount=D(amount),
                                       original_amount=D(amount), original_currency="EUR",
                                       category=category, created_by=me)
        tx("3202", salary)
        tx("-1500.55", taxes)
        tx("346.11", trip)                   # a refund
        tx("-39.45", drone)
        tx("-100")                           # uncategorised
        self.client.force_login(me)
        r = self.client.get("/reports/?year=2026&month=9&currency=EUR&scope=mine")
        rows = {(row["line"].category.name_en if row["line"].category else None): row["value"]
                for row in r.context["month_rows"]}
        self.assertEqual(rows, {"Work": D("1500.55"), "Fun": D("39.45"), None: D("100")})
        self.assertEqual(sum(rows.values()), r.context["month_expenses"])
        earned = {line.category.name_en: v for line, v in r.context["earned"]}
        self.assertEqual(earned, {"Work": D("3202"), "Fun": D("346.11")})
        self.assertEqual(sum(earned.values()), r.context["month_income"])
        # The Income rows hold their full-row link (else it covered the chart
        # and the month buttons, and every tap opened that category).
        self.assertNotContains(r, '<li class="row">')
        work_row = next(row for row in r.context["month_rows"] if row["line"].category == work)
        self.assertEqual([(c.category, v) for c, v in work_row["children"]], [(taxes, D("1500.55"))])
