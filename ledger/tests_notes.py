"""Changes from the November 2026 notes: Overview only with own + shared
accounts, page size / sort / page jump on the long lists, the Reports month
panels, and categories and descriptions learnt from earlier movements."""

import tempfile
from datetime import date, timedelta
from decimal import Decimal as D

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from . import importing, suggest
from .importers.base import ParsedLine
from .models import Account, Category, ImportLine, Profile, Transaction
from .services import add_transaction
from .tests_import import statement, upload
from .tests_pages import Base, tx


class OverviewTests(Base):
    def test_only_own_and_shared_accounts(self):
        Account.objects.create(name="Joint", currency="EUR", owner=self.me,
                               visibility=Account.SHARED)
        self.client.login(username="partner", password="pw-test-123456")
        html = self.client.get(reverse("home")).content.decode()
        self.assertIn("Her bank", html)
        self.assertIn("Joint", html)
        self.assertNotIn("Fineco", html)          # his personal account: not on her Overview
        self.assertNotIn("Secret", html)
        self.assertNotIn('href="/import/"><svg', html.split("<main")[-1])

    def test_year_so_far_against_last_year(self):
        today = timezone.localdate()
        food = Category.objects.create(name_en="Food", counts_as_spending=True)
        tx(self.fineco, today.replace(day=1), "-120", "Shop", category=food)
        tx(self.fineco, today.replace(year=today.year - 1, day=1), "-100", "Shop", category=food)
        self.login()
        year = self.client.get(reverse("home")).context["year"]
        self.assertEqual((year["spent"], year["spent_before"], year["spent_change"]),
                         (D("120"), D("100"), 20))
        self.assertEqual(year["months"][0]["value"], D("120"))     # this month first


class ListPagingTests(Base):
    def setUp(self):
        super().setUp()
        for n in range(30):
            tx(self.fineco, date(2026, 1, 1) + timedelta(days=n), f"-{n + 1}", f"Shop {n:02d}")

    def test_rows_per_page_is_remembered(self):
        self.login()
        page = self.client.get(reverse("transactions"), {"size": "25"}).context["page"]
        self.assertEqual(len(page.object_list), 25)
        self.assertEqual(Profile.objects.get(user=self.me).page_sizes["transactions"], 25)
        page = self.client.get(reverse("transactions")).context["page"]
        self.assertEqual(page.paginator.per_page, 25)               # saved for next time
        self.assertEqual(page.paginator.num_pages, 2)

    def test_jump_to_a_page_and_sort(self):
        self.login()
        resp = self.client.get(reverse("transactions"), {"size": "25", "page": "2", "sort": "old"})
        self.assertEqual([t.description for t in resp.context["page"].object_list],
                         ["Shop 25", "Shop 26", "Shop 27", "Shop 28", "Shop 29"])
        self.assertContains(resp, 'name="page" type="number"')
        first = self.client.get(reverse("transactions"), {"sort": "big"}).context["page"][0]
        self.assertEqual(first.amount, D("-30"))
        first = self.client.get(reverse("transactions"), {"sort": "name"}).context["page"][0]
        self.assertEqual(first.description, "Shop 00")

    def test_review_has_the_same_options(self):
        self.login()
        resp = self.client.get(reverse("review"), {"size": "25", "sort": "new"})
        self.assertEqual(resp.context["page"][0].description, "Shop 29")
        self.assertEqual(Profile.objects.get(user=self.me).page_sizes["review"], 25)


class ReportPanelTests(Base):
    def test_category_filters_the_income_and_expense_panels(self):
        food = Category.objects.create(name_en="Food", counts_as_spending=True)
        fun = Category.objects.create(name_en="Fun", counts_as_spending=True)
        work = Category.objects.create(name_en="Work")
        tx(self.fineco, date(2026, 3, 2), "-10", "Bread", category=food)
        tx(self.fineco, date(2026, 3, 3), "-50", "Dinner", category=food)
        tx(self.fineco, date(2026, 3, 4), "-30", "Cinema", category=fun)
        tx(self.fineco, date(2026, 3, 5), "900", "Invoice", category=work)
        self.login()
        ctx = self.client.get(reverse("reports"), {"year": 2026, "month": 3}).context
        (_k, income, _m, total_in), (_k2, expenses, _m2, total_out) = ctx["panels"]
        self.assertEqual([t.description for t, _v in expenses], ["Dinner", "Cinema", "Bread"])
        self.assertEqual((total_in, total_out), (D("900"), D("90")))
        ctx = self.client.get(reverse("reports"),
                              {"year": 2026, "month": 3, "cat": food.pk}).context
        expenses = ctx["panels"][1][1]
        self.assertEqual([t.description for t, _v in expenses], ["Dinner", "Bread"])
        self.assertEqual(ctx["panels"][0][1], [])
        self.assertContains(self.client.get(reverse("reports"),
                                            {"year": 2026, "month": 3, "cat": food.pk}),
                            f"month=2026-03&amp;type=out&amp;category={food.pk}")


    def test_opens_on_the_latest_month_with_movements(self):
        from unittest import mock
        food = Category.objects.create(name_en="Food", counts_as_spending=True)
        tx(self.fineco, date(2026, 11, 20), "-10", "Bread", category=food)
        self.login()
        with mock.patch("ledger.views.timezone.localdate", return_value=date(2026, 12, 1)):
            resp = self.client.get(reverse("reports"))
        self.assertEqual(resp.context["month"], 11)            # December is still empty
        html = resp.content.decode()
        self.assertNotIn("+0.00", html)
        with mock.patch("ledger.views.timezone.localdate", return_value=date(2026, 11, 25)):
            months = self.client.get(reverse("reports")).context["months"]
        self.assertEqual([m["n"] for m in months if m["future"]], [12])

    def test_a_sub_category_can_be_picked(self):
        house = Category.objects.create(name_en="House", counts_as_spending=True)
        rent = Category.objects.create(name_en="Rent", parent=house, counts_as_spending=True)
        bill = Category.objects.create(name_en="Bill", parent=house, counts_as_spending=True)
        tx(self.fineco, date(2026, 3, 2), "-500", "Landlord", category=rent)
        tx(self.fineco, date(2026, 3, 3), "-40", "Power", category=bill)
        self.login()
        resp = self.client.get(reverse("reports"), {"year": 2026, "month": 3, "cat": rent.pk})
        self.assertEqual(resp.context["open_cat"], str(house.pk))     # its general category stays open
        self.assertEqual([t.description for t, _v in resp.context["panels"][1][1]], ["Landlord"])
        html = resp.content.decode()
        self.assertIn(f"cat={bill.pk}", html)                          # siblings can be picked
        self.assertIn('href="#panels"', html)
        tx(self.fineco, date(2026, 3, 4), "-5", "Unknown")                # no category
        self.assertContains(self.client.get(reverse("reports"), {"year": 2026, "month": 3}),
                            "category=none&amp;date_from=2026-01-01&amp;date_to=2026-12-31")

@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class SuggestTests(Base):
    def test_bank_text_key_ignores_dates_and_times(self):
        self.assertEqual(suggest.text_key("SMOOTHIE CORNER 12/03/26 14:05"),
                         suggest.text_key("Smoothie  Corner 15/03/26 09:12"))
        self.assertNotEqual(suggest.text_key("Paid for Ref X9010"),
                            suggest.text_key("Paid for Ref X9008"))

    def test_qr_stand_ref_and_code_do_not_split_a_shop(self):
        """K PLUS: one car wash, several QR stands (Ref) and a stand code after QR."""
        wash = {suggest.text_key(t) for t in (
            "Payment K PLUS Paid for Ref X9002 Ksher_BC CAR WASH QR 11-22-3.V-AB_CD-100MF-ABCDE",
            "Payment K PLUS Paid for Ref X9004 Ksher_BC CAR WASH QR 11-22-3.V-AB_CD-100MF-ABCDE",
            "Payment K PLUS Paid for Ref X9003 Ksher_BC CAR WASH QR")}
        self.assertEqual(len(wash), 1)
        self.assertNotEqual(suggest.text_key("Payment K PLUS Paid for Ref X9005 Ksher_SANOOK GAME ZONE"),
                            wash.pop())
        # A QR payment whose name comes after "QR" keeps it.
        self.assertIn("ksher", suggest.text_key("Payment - QR P... MOBILE KSHER PAYMENT COMPANY L..."))

    def test_import_copies_category_and_description_of_last_time(self):
        food = Category.objects.create(name_en="Smoothies")
        tx(self.hers, date(2026, 3, 1), "-60", "Smoothie at Corner", category=food,
           bank_description="SMOOTHIE CORNER 01/03/26")
        st = statement([ParsedLine(date=date(2026, 7, 2), amount=D("-60"),
                                   description="SMOOTHIE CORNER 02/07/26")], currency="THB")
        from unittest import mock
        with mock.patch.dict(importing.PARSERS, {"fake": lambda f, password=None: st}):
            batch = importing.create_preview(user=self.her, parser="fake", uploaded_file=upload(),
                                             account=self.hers)
        line = batch.lines.get()
        self.assertEqual((line.action, line.category, line.suggested_description),
                         (ImportLine.NEW, food, "Smoothie at Corner"))
        importing.confirm(batch, user=self.her)
        new = Transaction.objects.get(date=date(2026, 7, 2))
        self.assertEqual((new.description, new.category), ("Smoothie at Corner", food))

    def test_typed_shop_gets_the_category_of_its_bank_lines(self):
        fast = Category.objects.create(name_en="Fast food")
        tx(self.fineco, date(2026, 3, 1), "-9", "", category=fast,
           bank_description="MCDONALDS CENTRAL Carta N. ***111")
        self.assertEqual(suggest.category_for(self.me, "McDonald"), fast)
        self.assertIsNone(suggest.category_for(self.me, "bar"))
        t, _new = add_transaction(user=self.me, account=self.fineco, date=date(2026, 3, 2),
                                  direction="out", amount="7", currency="EUR",
                                  description="McDonald")
        self.assertEqual(t.category, fast)
        self.login()
        data = self.client.get(reverse("add_suggest"), {"q": "mcdonald's"}).json()
        self.assertEqual(data["category"], fast.pk)

    def test_hidden_accounts_of_others_are_never_used(self):
        cat = Category.objects.create(name_en="Secret stuff")
        tx(self.secret, date(2026, 3, 1), "-9", "Mystery shop", category=cat)
        self.assertIsNone(suggest.category_for(self.her, "Mystery shop"))


class OperationsTests(Base):
    def test_admin_adds_a_future_and_a_split(self):
        from .models import Instrument, Split
        self.login()
        resp = self.client.post(reverse("instrument_new"), {
            "name": "E-mini S&P 500", "kind": "future", "asset_class": "index",
            "symbol": "ES", "currency": "usd", "multiplier": "50", "default_margin": "5",
            "price_symbol": "ES=F"})
        self.assertRedirects(resp, reverse("trades") + "#instruments", fetch_redirect_response=False)
        es = Instrument.objects.get(name="E-mini S&P 500")
        self.assertEqual((es.kind, es.currency, es.multiplier), ("future", "USD", D("50")))
        self.client.post(reverse("trades"), {"action": "split", "split-instrument": es.pk,
                                             "split-date": "2026-06-01", "split-ratio": "4"})
        self.assertEqual(Split.objects.get(instrument=es).ratio, D("4"))
        page = self.client.get(reverse("trades")).content.decode()
        self.assertIn("E-mini S&amp;P 500", page)
        self.assertIn('id="rates"', page)

    def test_others_cannot_edit_instruments_or_splits(self):
        from .models import Instrument
        inst = Instrument.objects.create(name="NETFLIX", currency="USD")
        self.client.login(username="partner", password="pw-test-123456")
        self.assertEqual(self.client.get(reverse("instrument_edit", args=[inst.pk])).status_code, 404)
        resp = self.client.post(reverse("trades"), {"action": "split", "split-instrument": inst.pk,
                                                    "split-date": "2026-06-01", "split-ratio": "4"})
        self.assertEqual(resp.status_code, 404)
        self.assertNotContains(self.client.get(reverse("trades")), 'id="rates"')

    def test_operations_and_assets_are_in_the_menu(self):
        self.login()
        html = self.client.get(reverse("home")).content.decode()
        self.assertIn('href="/trades/"', html)
        self.assertIn('href="/assets/"', html)


class TaxTests(Base):
    def setUp(self):
        super().setUp()
        self.work = Category.objects.create(name_en="Work")
        self.invoice = Category.objects.create(name_en="Invoices", parent=self.work)
        self.gift = Category.objects.create(name_en="Gifts")

    def test_forfettario_on_work_income_only(self):
        from . import taxes
        conf = taxes.settings_for(self.me)
        conf.enabled = True
        conf.save()
        conf.work_categories.set([self.work])
        tx(self.fineco, date(2026, 2, 1), "10000", "Client A", category=self.invoice)
        tx(self.fineco, date(2026, 3, 1), "20000", "Client B", category=self.work)
        tx(self.fineco, date(2026, 3, 2), "500", "Mom", category=self.gift)      # not work
        tx(self.fineco, date(2025, 12, 31), "999", "Old", category=self.work)    # other year
        w = taxes.work_tax(self.me, 2026)
        self.assertEqual(w.income, D("30000.00"))
        self.assertEqual(w.taxable, D("23400.00"))           # x 78%
        self.assertEqual(w.inps, D("6100.38"))               # x 26.07%
        # INPS paid in 2026: on the 999 of 2025, balance 203.14 + advance 80%
        self.assertEqual(w.inps_deducted, D("365.65"))
        self.assertEqual(w.tax, D("1151.72"))                # (23400 - 365.65) x 5%
        self.assertEqual(w.total, D("7252.10"))

    def test_off_by_default_and_per_user(self):
        from . import taxes
        self.assertIsNone(taxes.work_tax(self.her, 2026))
        self.login()
        resp = self.client.post(reverse("work_taxes"), {
            "enabled": "on", "regime": "forfettario",
            "coefficient_pct": "78", "tax_rate_pct": "5", "inps_pct": "26.07",
            "work_categories": [self.work.pk]})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(taxes.settings_for(self.me).enabled)
        self.assertIsNone(taxes.work_tax(self.her, 2026))
        tx(self.fineco, timezone.localdate().replace(day=1), "1000", "Client", category=self.work)
        page = self.client.get(reverse("net_worth"))
        self.assertEqual(page.context["taxes"]["work"].income, D("1000.00"))

    def test_specific_category_leaves_its_siblings_out(self):
        from . import taxes
        from .forms import TaxSettingsForm
        naspi = Category.objects.create(name_en="NASPI", parent=self.work)
        conf = taxes.settings_for(self.me)
        form = TaxSettingsForm(instance=conf)
        labels = [label for _v, label in form.fields["work_categories"].choices]
        self.assertIn("Work › Invoices", labels)
        self.assertLess(labels.index("Work"), labels.index("Work › Invoices"))
        conf.work_categories.set([self.invoice])                     # not NASPI
        tx(self.fineco, date(2026, 2, 1), "1000", "Client", category=self.invoice)
        tx(self.fineco, date(2026, 2, 2), "900", "NASPI", category=naspi)
        self.assertEqual(taxes.work_tax(self.me, 2026, force=True).income, D("1000.00"))
        conf.work_categories.set([self.work])                        # the whole of Work
        self.assertEqual(taxes.work_tax(self.me, 2026, force=True).income, D("1900.00"))

    def test_work_taxes_page(self):
        from . import taxes
        conf = taxes.settings_for(self.me)
        conf.work_categories.set([self.work])
        today = timezone.localdate()
        tx(self.fineco, today.replace(day=1), "1000", "Client", category=self.invoice)
        tx(self.fineco, today.replace(day=1), "50", "Mom", category=self.gift)
        self.login()
        page = self.client.get(reverse("work_taxes"))
        self.assertContains(page, "The estimate is off")          # a preview until switched on
        est = page.context["est"]
        self.assertEqual((est.income, est.taxable), (D("1000.00"), D("780.00")))
        self.assertEqual([t.description for t, _v in page.context["items"]], ["Client"])
        self.assertEqual(page.context["months"][today.month - 1]["value"], D("1000.00"))
        self.assertNotContains(self.client.get(reverse("profile")), "work_categories")
        self.assertContains(self.client.get(reverse("home")), 'href="/work-taxes/"')


class LanguageAITests(Base):
    def setUp(self):
        super().setUp()
        import shutil
        import tempfile as tf
        from pathlib import Path
        self.tmp = Path(tf.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.override = override_settings(DATA_DIR=self.tmp)
        self.override.enable()
        self.addCleanup(self.override.disable)

    def test_ai_suggestion_is_shown_before_it_is_saved(self):
        from unittest import mock

        from . import languages
        msgid, before = next((m, t) for m, t in languages.catalogue("it")
                             if t and "%" not in m)
        self.login()
        url = reverse("language_texts", args=["it"]) + f"?q={msgid}"
        page = self.client.get(url)
        n = next(i for i, (m, _t) in enumerate(page.context["page"], 1) if m == msgid)
        env = {"AI_PROVIDER": "groq", "AI_API_KEY": "test-key-not-real", "AI_MODEL": ""}
        with mock.patch.dict("os.environ", env), \
                mock.patch("ledger.ai.translate_app_texts", return_value=["Nuova versione"]):
            self.client.post(url, {f"m_{n}": msgid, f"t_{n}": before, "ai_one": str(n)})
            page = self.client.get(url)
        self.assertContains(page, "Nuova versione")
        self.assertEqual(dict(languages.catalogue("it"))[msgid], before)     # not saved yet
        self.client.post(url, {"apply_ai": "1", "ok_1": "on", "pm_1": msgid,
                               "pa_1": "Nuova versione"})
        self.assertEqual(dict(languages.catalogue("it"))[msgid], "Nuova versione")



class TaxDueTests(Base):
    """What has to be paid in a year: balance of the year before + advances."""

    def setUp(self):
        super().setUp()
        from . import taxes
        self.work = Category.objects.create(name_en="Work")
        self.f24 = Category.objects.create(name_en="Taxes", parent=self.work)
        self.conf = taxes.settings_for(self.me)
        self.conf.enabled = True
        self.conf.save()
        self.conf.work_categories.set([self.work])
        self.conf.payment_categories.set([self.f24])

    def test_advances(self):
        from .taxes import _advances
        self.assertEqual(_advances(D("50"), D("0")), (D("0.00"), D("0.00")))       # too small
        self.assertEqual(_advances(D("200"), D("0")), (D("0.00"), D("200.00")))    # November only
        self.assertEqual(_advances(D("1000"), D("1000")),                          # 50/50 + INPS 80%
                         (D("900.00"), D("900.00")))

    def test_first_year_then_balance_and_advances(self):
        from . import taxes
        self.conf.start_year = 2025
        self.conf.save()
        tx(self.fineco, date(2024, 5, 1), "50000", "Before the activity", category=self.work)
        tx(self.fineco, date(2025, 5, 1), "30000", "Client", category=self.work)
        self.assertEqual(taxes.work_tax(self.me, 2024, force=True).income, D("0"))
        due25 = taxes.due_in(self.me, 2025, today=date(2025, 12, 1))
        self.assertEqual(due25.total, D("0"))                  # first year: nothing due
        tx(self.fineco, date(2026, 6, 30), "-5000", "F24", category=self.f24)
        tx(self.fineco, date(2026, 7, 1), "-100", "Lunch", category=self.work)   # not a tax
        # July: the 2026 advances follow the 2026 income so far, none yet
        due = taxes.due_in(self.me, 2026, today=date(2026, 7, 15))
        self.assertTrue(due.progressive)
        self.assertEqual((due.advance_june, due.advance_nov), (D("0"), D("0")))
        self.assertEqual((due.usual_june, due.usual_nov), (D("3025.15"), D("3025.15")))
        self.assertEqual(due.usual_total, D("7270.38") + D("6050.30"))
        # 2025, first year: INPS 6100.38 + tax 1170 (no INPS paid in 2025)
        self.assertEqual(due.balance, D("7270.38"))
        tx(self.fineco, date(2026, 7, 10), "1000", "Client", category=self.work)
        grew = taxes.due_in(self.me, 2026, today=date(2026, 7, 15))
        self.assertGreater(grew.advance_nov, 0)                 # each payment adds to them
        Transaction.objects.filter(date=date(2026, 7, 10)).delete()
        # After 30 November: the ones from 2025, as the accountant asks them
        due = taxes.due_in(self.me, 2026, today=date(2026, 12, 15))
        self.assertFalse(due.progressive)
        self.assertEqual(due.advance_june, D("3025.15"))       # 1170x50% + 6100.38x40%
        self.assertEqual(due.advance_nov, D("3025.15"))
        self.assertEqual(due.paid, D("5000.00"))
        self.assertEqual(due.left, due.total - D("5000.00"))
        self.assertFalse(due.estimated_basis)
        # 2027: the 2026 advances are taken off the 2026 balance
        nxt = taxes.due_in(self.me, 2027, today=date(2026, 7, 15))
        self.assertTrue(nxt.estimated_basis)
        self.assertEqual(nxt.balance, D("0"))                  # no 2026 income yet
        # 2026 deducts the INPS paid in 2026: 2025's balance + 80% advances
        tx(self.fineco, date(2026, 3, 1), "10000", "Client", category=self.work)
        w = taxes.work_tax(self.me, 2026, force=True)
        self.assertEqual(w.inps_deducted, D("10980.68"))        # 6100.38 + 4880.30
        self.assertEqual(w.tax, D("0.00"))                       # more INPS paid than taxable

    def test_amounts_from_the_accountant(self):
        from . import taxes
        from .models import TaxYearFigures
        self.conf.start_year = 2025
        self.conf.save()
        tx(self.fineco, date(2025, 5, 1), "30000", "Client", category=self.work)
        self.login()
        resp = self.client.post(reverse("work_taxes") + "?year=2026", {
            "action": "figures", "fig-balance": "", "fig-advance_june": "",
            "fig-advance_nov": "1250.00"})
        self.assertEqual(resp.status_code, 302)
        due = taxes.due_in(self.me, 2026, today=date(2026, 12, 1))
        self.assertTrue(due.from_accountant)
        self.assertEqual(due.advance_nov, D("1250.00"))
        self.assertEqual(due.advance_june, D("3025.15"))       # still the estimate
        self.assertTrue(taxes.settings_for(self.me).enabled)   # settings untouched
        # 2027's balance takes off the advances really asked for 2026
        TaxYearFigures.objects.filter(year=2026).update(advance_june=D("1000"))
        tx(self.fineco, date(2026, 5, 1), "30000", "Client", category=self.work)
        w26 = taxes.work_tax(self.me, 2026, force=True)
        self.assertEqual(taxes.due_in(self.me, 2027, today=date(2026, 12, 1)).balance,
                         w26.total - D("2250.00"))
        self.client.post(reverse("work_taxes") + "?year=2026", {"action": "figures"})
        self.assertFalse(TaxYearFigures.objects.exists())       # all empty: estimate again

    def test_pages_show_it(self):
        today = timezone.localdate()
        tx(self.fineco, date(today.year - 1, 3, 1), "10000", "Client", category=self.work)
        tx(self.fineco, today.replace(day=1), "-300", "F24", category=self.f24)
        tx(self.fineco, today.replace(day=1), "50000", "Client", category=self.work)
        self.login()
        page = self.client.get(reverse("work_taxes"))
        self.assertContains(page, f"To pay in {today.year}")
        self.assertEqual(page.context["due"].paid, D("300.00"))
        self.assertEqual([t.description for t, _v in page.context["payments"]], ["F24"])
        self.assertContains(page, 'name="payment_categories"')
        nxt = self.client.get(reverse("work_taxes") + f"?year={today.year + 1}")
        self.assertContains(nxt, f"usual: −")                  # the advances from this year
        nw = self.client.get(reverse("net_worth"))
        self.assertNotContains(nw, "Taxes to pay (estimate)")     # one figure, no panel
        t = nw.context["taxes"]
        self.assertEqual(t["due_left"], t["due"].left)
        self.assertGreater(t["next_total"], 0)                  # this year's income
        self.assertEqual(t["total"], t["due_left"] + t["next_total"] + t["capital"])
