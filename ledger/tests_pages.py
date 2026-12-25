"""Pages: edit and delete, Review, accounts, fees and overnight costs, P&L,
charts in every locale, account logos and colours."""

import io
from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from . import charts, pnl, reports
from .models import (Account, Category, FeeRule, FxRate, Instrument, Price, Split, Trade,
                     Transaction)
from .networth import Valuer

User = get_user_model()


def tx(account, d, amount, desc="", **kw):
    return Transaction.objects.create(account=account, date=d, amount=D(amount),
                                      original_amount=D(amount),
                                      original_currency=account.currency, description=desc,
                                      created_by=account.owner, **kw)


class Base(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        self.hers = Account.objects.create(name="Her bank", currency="THB", owner=self.her)
        self.secret = Account.objects.create(name="Secret", currency="EUR", owner=self.me,
                                             visibility=Account.HIDDEN)

    def login(self, who="alex"):
        self.client.login(username=who, password="pw-test-123456")


class EditTests(Base):
    def test_edit_and_delete_own_movement(self):
        t = tx(self.fineco, date(2026, 3, 1), "-20", "Pizza")
        food = Category.objects.create(name_en="Restaurants",
                                       parent=Category.objects.create(name_en="Food"))
        self.login()
        resp = self.client.post(reverse("transaction_edit", args=[t.pk]), {
            "direction": "out", "amount_abs": "25.50", "date": "2026-03-02",
            "account": self.fineco.pk, "description": "Pizza and beer", "category": food.pk,
            "original_currency": "EUR", "note": "", "next": "/transactions/"})
        self.assertRedirects(resp, "/transactions/")
        t.refresh_from_db()
        self.assertEqual((t.amount, t.original_amount, t.category, t.date),
                         (D("-25.50"), D("-25.50"), food, date(2026, 3, 2)))
        self.client.post(reverse("transaction_edit", args=[t.pk]), {"delete": "1"})
        self.assertFalse(Transaction.objects.filter(pk=t.pk).exists())

    def test_other_currency_is_kept(self):
        t = tx(self.fineco, date(2026, 3, 1), "-13")
        self.login()
        self.client.post(reverse("transaction_edit", args=[t.pk]), {
            "direction": "out", "amount_abs": "13.10", "date": "2026-03-01",
            "account": self.fineco.pk, "description": "", "original_currency": "THB",
            "original_abs": "500", "note": ""})
        t.refresh_from_db()
        self.assertEqual((t.original_amount, t.original_currency), (D("-500"), "THB"))

    def test_partner_cannot_edit_my_movement(self):
        t = tx(self.fineco, date(2026, 3, 1), "-20")
        self.login("partner")
        self.assertEqual(self.client.get(reverse("transaction_edit", args=[t.pk])).status_code, 404)

    def test_external_next_is_ignored(self):
        t = tx(self.fineco, date(2026, 3, 1), "-20")
        self.login()
        resp = self.client.post(reverse("transaction_edit", args=[t.pk]),
                                {"delete": "1", "next": "https://evil.example/"})
        self.assertRedirects(resp, reverse("transactions"))

    def test_date_range_filter(self):
        tx(self.fineco, date(2026, 3, 1), "-1", "march")
        tx(self.fineco, date(2026, 4, 1), "-1", "april")
        self.login()
        resp = self.client.get(reverse("transactions"),
                               {"date_from": "2026-03-15", "date_to": "2026-04-30"})
        self.assertEqual([t.description for t in resp.context["page"]], ["april"])
        resp = self.client.get(reverse("transactions"), {"date_from": "nonsense"})
        self.assertEqual(resp.status_code, 200)


class ReviewTests(Base):
    def test_toggle_and_confirm_page(self):
        a = tx(self.fineco, date(2026, 3, 1), "-1")
        b = tx(self.fineco, date(2026, 3, 2), "-2")
        self.login()
        resp = self.client.post(reverse("review_toggle", args=[a.pk]), {"confirmed": "1"})
        self.assertTrue(resp.json()["confirmed"])
        a.refresh_from_db()
        self.assertTrue(a.confirmed and a.confirmed_at)
        self.client.post(reverse("review") + "?status=todo", {"confirm_page": "1",
                                                              "ids": [a.pk, b.pk]})
        b.refresh_from_db()
        self.assertTrue(b.confirmed)
        resp = self.client.get(reverse("review"), {"status": "todo"})
        self.assertEqual(len(resp.context["page"].object_list), 0)

    def test_only_for_the_admin(self):
        t = tx(self.hers, date(2026, 3, 1), "-1")
        self.login("partner")
        for url in (reverse("review"), reverse("fees"), reverse("fee_edit", args=[self.hers.pk])):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.post(reverse("review_toggle", args=[t.pk]),
                                          {"confirmed": "1"}).status_code, 404)


@override_settings(MEDIA_ROOT="test-media-tmp")
class AccountTests(Base):
    def tearDown(self):
        import shutil
        shutil.rmtree("test-media-tmp", ignore_errors=True)

    def png(self, size=(600, 300)):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", size, (200, 30, 30)).save(buf, format="JPEG")
        return SimpleUploadedFile("logo.jpg", buf.getvalue(), content_type="image/jpeg")

    def test_logo_is_reencoded_and_served_to_viewers_only(self):
        self.login()
        resp = self.client.post(reverse("account_edit", args=[self.secret.pk]), {
            "name": "Secret", "logo": self.png(), "color": "#1a5fb4", "sort_order": "5",
            "show_on_overview": "on", "visibility": "hidden", "is_active": "on",
            "owner": self.me.pk, "kind": "bank", "currency": "EUR", "bank_ref": "",
            "opening_balance": "0", "opening_date": "2026-01-01"})
        self.assertRedirects(resp, reverse("accounts"))
        self.secret.refresh_from_db()
        from PIL import Image
        img = Image.open(self.secret.logo.path)
        self.assertEqual(img.format, "PNG")
        self.assertLessEqual(max(img.size), 256)
        self.assertEqual(self.client.get(reverse("account_logo", args=[self.secret.pk])).status_code, 200)
        self.login("partner")
        self.assertEqual(self.client.get(reverse("account_logo", args=[self.secret.pk])).status_code, 404)
        # The file gone (a database copied without the media folder): 404, not an error.
        self.login()
        Account.objects.filter(pk=self.secret.pk).update(logo="logos/gone.png")
        self.assertEqual(self.client.get(reverse("account_logo", args=[self.secret.pk])).status_code, 404)

    def test_not_an_image_is_refused(self):
        self.login()
        bad = SimpleUploadedFile("x.png", b"<svg onload=alert(1)>", content_type="image/png")
        resp = self.client.post(reverse("account_edit", args=[self.fineco.pk]), {
            "name": "Fineco", "logo": bad, "sort_order": "1", "visibility": "personal",
            "is_active": "on", "owner": self.me.pk, "kind": "bank", "currency": "EUR",
            "opening_balance": "0", "opening_date": "2026-01-01"})
        self.assertEqual(resp.status_code, 400)

    def test_partner_edits_only_the_look_of_her_accounts(self):
        self.login("partner")
        self.assertEqual(self.client.get(reverse("account_edit", args=[self.fineco.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("account_new")).status_code, 404)
        resp = self.client.post(reverse("account_edit", args=[self.hers.pk]), {
            "name": "KBank", "sort_order": "1", "visibility": "personal", "is_active": "on",
            "owner": self.me.pk, "opening_balance": "999"})
        self.assertRedirects(resp, reverse("accounts"))
        self.hers.refresh_from_db()
        self.assertEqual((self.hers.name, self.hers.owner, self.hers.opening_balance),
                         ("KBank", self.her, D("0")))

    def test_hidden_from_overview(self):
        self.fineco.show_on_overview = False
        self.fineco.save()
        self.login()
        self.assertNotContains(self.client.get(reverse("home")), "Fineco")


class FeesAndPnlTests(Base):
    def setUp(self):
        super().setUp()
        FxRate.objects.create(date=date(2024, 1, 1), base="EUR", quote="USD", rate=D("1.25"))
        self.nflx = Instrument.objects.create(name="NETFLIX", currency="USD",
                                              default_margin=D("20"))

    def trade(self, d, side, qty, price, closed_on=None, paired=False):
        return Trade.objects.create(account=self.fineco, instrument=self.nflx, date=d, side=side,
                                    quantity=D(qty), price=D(price), fx_rate=D("1.25"),
                                    counter_value_eur=D(qty) * D(price) / D("1.25"),
                                    margin_pct=D("20"), closed_on=closed_on, paired=paired)

    def test_overnight_estimate_flat_rule(self):
        from .models import OvernightRule
        self.trade(date(2024, 1, 10), "buy", "10", "100")
        Price.objects.create(instrument=self.nflx, date=date(2024, 1, 31), close=D("150"))
        FeeRule.objects.create(account=self.fineco, overnight_net_of_margin=False)
        OvernightRule.objects.create(account=self.fineco, side="long", reference="none",
                                     addon_pct=D("7.2"))
        [pos] = Valuer(self.me, target="EUR").at(date(2024, 1, 31)).positions
        # 10 x 150 USD / 1.25 = 1,200 EUR x 7.2% / 360 = 0.24 a night
        self.assertEqual(pos.overnight_day, D("0.24"))
        self.assertEqual(pos.overnight_explain, "7.20%")

    def test_overnight_fineco_rules_net_of_margin(self):
        from . import overnight
        from .models import ReferenceRate
        self.trade(date(2024, 1, 10), "buy", "10", "100")
        Price.objects.create(instrument=self.nflx, date=date(2024, 1, 31), close=D("150"))
        ReferenceRate.objects.create(currency="USD", date=date(2024, 1, 30), rate_pct=D("3.95"))
        ReferenceRate.objects.create(currency="USD", date=date(2024, 2, 5), rate_pct=D("9"))
        overnight.load_fineco(self.fineco)
        [pos] = Valuer(self.me, target="EUR").at(date(2024, 1, 31)).positions
        # Long share: SOFR 3.95% (the last one before the day) + 2.50% on the value net of margin
        value = D("1200") - pos.margin
        self.assertEqual(pos.overnight_day, (value * D("6.45") / 100 / 360).quantize(D("0.01")))
        self.assertEqual(pos.overnight_explain, "SOFR 3.95% + 2.50% = 6.45%")

    def test_overnight_short_is_received_when_reference_is_high(self):
        from . import overnight
        from .models import ReferenceRate
        self.nflx.asset_class = Instrument.INDEX
        self.nflx.save()
        self.trade(date(2024, 1, 10), "sell", "10", "100")
        Price.objects.create(instrument=self.nflx, date=date(2024, 1, 31), close=D("150"))
        ReferenceRate.objects.create(currency="USD", date=date(2024, 1, 30), rate_pct=D("4"))
        overnight.load_fineco(self.fineco)
        [pos] = Valuer(self.me, target="EUR").at(date(2024, 1, 31)).positions
        # Short index: 2.50% - 4% = -1.50% -> received
        self.assertLess(pos.overnight_day, 0)
        self.assertIn("= -1.50%", pos.overnight_explain)

    def test_realised_fifo_across_a_split(self):
        self.trade(date(2024, 1, 10), "buy", "10", "100", date(2024, 3, 1), True)
        Split.objects.create(instrument=self.nflx, date=date(2024, 2, 1), ratio=D("10"))
        self.trade(date(2024, 3, 1), "sell", "100", "12", paired=True)
        [r] = pnl.realised_trades(list(Trade.objects.order_by("date", "id")))
        # 100 shares bought at 10 (after the split), sold at 12: 200 USD / 1.25
        self.assertEqual((r.quantity, r.open_price, r.pl_eur), (D("100"), D("10"), D("160.00")))

    def test_pnl_page_with_dividends_and_fees(self):
        self.trade(date(2024, 1, 10), "buy", "10", "100", date(2024, 1, 20), True)
        self.trade(date(2024, 1, 20), "sell", "10", "110", paired=True)
        trading = Category.objects.create(name_en="Trading", is_trading=True)
        divs = Category.objects.create(name_en="Dividends", parent=trading)
        charges = Category.objects.create(name_en="Charges", parent=trading)
        tx(self.fineco, date(2024, 1, 15), "3", category=divs)
        tx(self.fineco, date(2024, 1, 16), "-1.50", category=charges)
        s = pnl.summarize(self.me, today=date(2024, 2, 1))
        [y] = s.years
        self.assertEqual((y.realised, y.dividends, y.fees, y.net),
                         (D("80.00"), D("3"), D("-1.50"), D("81.50")))
        self.login()
        resp = self.client.get(reverse("pnl"))
        self.assertContains(resp, "NETFLIX")

    def test_instrument_net_of_its_fees_and_dividends(self):
        self.trade(date(2024, 1, 10), "buy", "10", "100", date(2024, 1, 20), True)
        self.trade(date(2024, 1, 20), "sell", "10", "110", paired=True)
        trading = Category.objects.create(name_en="Trading", is_trading=True)
        divs = Category.objects.create(name_en="Dividends", parent=trading)
        charges = Category.objects.create(name_en="Charges", parent=trading)
        tx(self.fineco, date(2024, 1, 15), "3", category=divs,
           bank_description="Div.su 10,000 NETFLIX")
        tx(self.fineco, date(2024, 1, 20), "-11.50", category=charges,
           bank_description="Oneri su derivati NETFLIX CD123")
        tx(self.fineco, date(2024, 1, 31), "-2", category=charges,
           bank_description="Imposta di bollo")                   # no instrument
        s = pnl.summarize(self.me, today=date(2024, 2, 1))
        [row] = s.instruments
        self.assertEqual((row.realised, row.costs, row.total),
                         (D("80.00"), D("-8.50"), D("71.50")))
        self.assertEqual(s.years[0].fees, D("-13.50"))            # the year has them all

    def test_costs_go_with_the_closing_of_their_position(self):
        FxRate.objects.create(date=date(2025, 1, 1), base="EUR", quote="USD", rate=D("1.25"))
        self.trade(date(2024, 12, 1), "buy", "10", "100", date(2025, 1, 10), True)
        self.trade(date(2025, 1, 10), "sell", "10", "110", paired=True)     # +80
        self.trade(date(2025, 2, 1), "buy", "10", "100")                     # still open
        trading = Category.objects.create(name_en="Trading", is_trading=True)
        charges = Category.objects.create(name_en="Charges", parent=trading)
        divs = Category.objects.create(name_en="Dividends", parent=trading)
        tx(self.fineco, date(2024, 12, 31), "-6", category=charges,          # paid in 2024
           bank_description="Oneri su derivati NETFLIX")
        tx(self.fineco, date(2025, 1, 10), "2", category=divs,
           bank_description="Div.su 10,000 NETFLIX")
        tx(self.fineco, date(2025, 3, 1), "-4", category=charges,           # the open one
           bank_description="Oneri su derivati NETFLIX")
        s = pnl.summarize(self.me, today=date(2025, 3, 2))
        self.assertEqual([y.year for y in s.years], [2024, 2025])
        y24, y25 = s.years
        self.assertEqual((y24.fees, y24.before_tax), (D("0"), D("0")))
        self.assertEqual((y25.realised, y25.fees, y25.dividends, y25.before_tax),
                         (D("80.00"), D("-6"), D("2"), D("76.00")))     # Fineco's P&L
        [r] = s.realised
        self.assertEqual((r.costs, r.net), (D("-4"), D("76.00")))
        self.assertEqual(s.instruments[0].costs, D("-4"))
        self.assertEqual(s.open_pl, D("-4"))          # no price yet: only its cost so far

    def test_closing_takes_the_euros_the_broker_credited(self):
        # Friday 7 Nov 2025: closed at +80 EUR at the rate of the trade, the
        # broker credited 80.90 at its own rate.
        self.trade(date(2025, 11, 3), "buy", "10", "100", date(2025, 11, 7), True)
        self.trade(date(2025, 11, 7), "sell", "10", "110", paired=True)
        self.trade(date(2025, 11, 20), "buy", "10", "100", date(2026, 1, 5), True)
        self.trade(date(2026, 1, 5), "sell", "10", "100", paired=True)
        trading = Category.objects.create(name_en="Trading", is_trading=True)
        divs = Category.objects.create(name_en="Dividends", parent=trading)
        dossier = Category.objects.create(
            name_en="Dossier", parent=Category.objects.create(name_en="Banks"))
        tx(self.fineco, date(2025, 11, 7), "80.90",
           bank_description="Margine di variazione derivati NETFLIX")
        # Booked on Monday for Friday: the position closed on Friday, in 2025.
        tx(self.fineco, date(2025, 11, 10), "-0.30", category=divs,
           bank_description="Div.su 10,000 NETFLIX")
        tx(self.fineco, date(2025, 10, 6), "-6.80", category=dossier,
           bank_description="Addebito imposta di bollo Dossier")
        s = pnl.summarize(self.me, today=date(2026, 2, 1))
        y25, y26 = s.years
        self.assertEqual((y25.realised, y25.dividends, y25.fees, y25.before_tax, y25.tax),
                         (D("80.90"), D("-0.30"), D("0"), D("80.60"), D("-6.80")))
        self.assertEqual((y26.realised, y26.dividends), (D("0.00"), D("0")))

    def test_future_keeps_its_own_result(self):
        self.nflx.kind = "future"
        self.nflx.save()
        self.trade(date(2025, 11, 3), "buy", "10", "100", date(2025, 11, 7), True)
        self.trade(date(2025, 11, 7), "sell", "10", "110", paired=True)
        tx(self.fineco, date(2025, 11, 7), "5",         # only that day's margin
           bank_description="Margine di variazione derivati NETFLIX")
        self.assertEqual(pnl.summarize(self.me, today=date(2026, 2, 1)).years[0].realised,
                         D("80.00"))

    def test_year_against_the_net_worth_of_1_january(self):
        tx(self.fineco, date(2024, 6, 1), "1000", "Deposit")
        self.trade(date(2025, 3, 1), "buy", "10", "100", date(2025, 3, 5), True)
        self.trade(date(2025, 3, 5), "sell", "10", "110", paired=True)     # +80 EUR
        self.login()
        page = self.client.get(reverse("pnl") + "?currency=EUR")
        rows = {b["y"].year: b for b in page.context["bars"]}
        self.assertEqual(rows[2025]["nw_start"], D("1000"))
        self.assertAlmostEqual(float(rows[2025]["of_nw"]), 8.0)        # 80 / 1,000
        self.assertContains(page, "+8.0%")
        # Nothing on 1 January: no percentage.
        tx(self.fineco, date(2024, 6, 1), "-1000", "Back")
        page = self.client.get(reverse("pnl") + "?currency=EUR")
        self.assertIsNone(page.context["bars"][0]["of_nw"])

    def test_instrument_table_for_one_year(self):
        self.trade(date(2024, 1, 10), "buy", "10", "100", date(2024, 1, 20), True)
        self.trade(date(2024, 1, 20), "sell", "10", "110", paired=True)
        FxRate.objects.create(date=date(2025, 1, 1), base="EUR", quote="USD", rate=D("1.25"))
        self.trade(date(2025, 3, 1), "buy", "10", "100", date(2025, 3, 5), True)
        self.trade(date(2025, 3, 5), "sell", "10", "90", paired=True)
        charges = Category.objects.create(
            name_en="Charges", parent=Category.objects.create(name_en="Trading", is_trading=True))
        tx(self.fineco, date(2024, 1, 20), "-5", category=charges,
           bank_description="Oneri su derivati NETFLIX")
        s = pnl.summarize(self.me, today=date(2025, 6, 1), instrument_year=2025)
        [row] = s.instruments
        self.assertEqual((row.trades, row.realised, row.costs), (2, D("-80.00"), D("0")))
        self.assertEqual(len(s.years), 2)                          # the years stay whole
        self.assertEqual(pnl.summarize(self.me, today=date(2025, 6, 1)).instruments[0].realised,
                         D("0.00"))
        self.assertEqual(pnl.summarize(self.me, today=date(2025, 6, 1), instrument_year=2023)
                         .instruments, [])
        self.login()
        page = self.client.get(reverse("pnl") + "?iyear=2025")
        self.assertEqual(page.context["iyear"], 2025)
        self.assertContains(page, 'href="?iyear=2024')

    def test_trade_form_takes_the_rate_of_the_day(self):
        from .forms import TradeForm
        FxRate.objects.create(date=date(2026, 12, 1), base="EUR", quote="USD", rate=D("1.0907"))
        for typed in ("", "1"):                 # empty, or the old default of 1
            form = TradeForm({"account": self.fineco.pk, "instrument": self.nflx.pk,
                              "date": "2026-12-01", "side": "sell", "quantity": "10",
                              "price": "417.37", "fx_rate": typed, "note": ""}, user=self.me)
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.cleaned_data["fx_rate"], D("1.090700"))
            self.assertEqual(form.cleaned_data["counter_value_eur"], D("3826.63"))
        form = TradeForm({"account": self.fineco.pk, "instrument": self.nflx.pk,
                          "date": "2020-01-01", "side": "sell", "quantity": "10",
                          "price": "417.37", "fx_rate": "", "note": ""}, user=self.me)
        self.assertFalse(form.is_valid())                          # no rate that day

    def test_fee_page(self):
        self.login()
        self.assertContains(self.client.get(reverse("fees")), "Fineco")
        url = reverse("fee_edit", args=[self.fineco.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        resp = self.client.post(url, {
            "commission_fixed": "0", "commission_pct": "0", "stamp_duty_pct": "0.2",
            "yearly_fee": "0", "note": "", "overnight_net_of_margin": "on",
            "rules-TOTAL_FORMS": "1", "rules-INITIAL_FORMS": "0",
            "rules-MIN_NUM_FORMS": "0", "rules-MAX_NUM_FORMS": "1000",
            "rules-0-asset_class": "index", "rules-0-side": "long",
            "rules-0-currency_scope": "non_eur", "rules-0-reference": "plus",
            "rules-0-addon_pct": "2.5"})
        self.assertRedirects(resp, reverse("fees"))
        self.assertEqual(self.fineco.fees.stamp_duty_pct, D("0.200"))
        [rule] = self.fineco.overnight_rules.all()
        self.assertEqual((rule.asset_class, rule.currency_scope, rule.addon_pct),
                         ("index", "non_eur", D("2.5")))

    def test_load_fineco_and_typed_rate(self):
        self.login()
        self.client.post(reverse("fee_edit", args=[self.fineco.pk]), {"action": "fineco"})
        self.assertEqual(self.fineco.overnight_rules.count(), 10)
        self.client.post(reverse("trades"), {"action": "rate", "currency": "gbp",
                                           "date": "2024-02-01", "rate": "4,7"})
        from .models import ReferenceRate
        self.assertEqual(ReferenceRate.objects.get(currency="GBP").rate_pct, D("4.7"))
        self.client.post(reverse("trades"), {"action": "types", f"type_{self.nflx.pk}": "index"})
        self.nflx.refresh_from_db()
        self.assertEqual(self.nflx.asset_class, "index")

    def test_fees_are_admin_only(self):
        self.client.logout()
        self.client.login(username="partner", password="pw-test-123456")
        self.assertNotEqual(self.client.get(reverse("fees")).status_code, 200)


class OvernightRuleTests(TestCase):
    def rule(self, **kw):
        from .models import OvernightRule
        return OvernightRule(**{"asset_class": "any", "side": "any", "currency_scope": "any",
                                "reference": "none", "addon_pct": D("1"), **kw})

    def test_most_specific_rule_wins(self):
        from .overnight import best_rule
        general = self.rule(addon_pct=D("1"))
        index = self.rule(asset_class="index", addon_pct=D("2"))
        index_usd_long = self.rule(asset_class="index", side="long", currency_scope="non_eur",
                                   addon_pct=D("3"))
        rules = [general, index, index_usd_long]
        self.assertIs(best_rule(rules, "index", "long", "USD"), index_usd_long)
        self.assertIs(best_rule(rules, "index", "long", "EUR"), index)
        self.assertIs(best_rule(rules, "share", "short", "USD"), general)
        self.assertIsNone(best_rule([index], "share", "long", "USD"))

    def test_describe(self):
        self.assertEqual(self.rule(reference="plus", addon_pct=D("2.5")).describe(), "ref + 2.5%")
        self.assertEqual(self.rule(reference="minus", addon_pct=D("2.5")).describe(), "2.5% − ref")


    def test_migration_preload_matches_the_fineco_list(self):
        import importlib
        from .overnight import FINECO_RULES
        mig = importlib.import_module("ledger.migrations.0017_overnight_rules")
        self.assertEqual(sorted(mig.FINECO),
                         sorted((c, s, ref, pct) for c, s, _, ref, pct in FINECO_RULES))


class ReferenceRateDownloadTests(TestCase):
    def test_euribor_and_sofr(self):
        from unittest import mock
        from . import overnight
        from .models import ReferenceRate
        ecb = {"dataSets": [{"series": {"0:0": {"observations": {"0": [2.4358], "1": [2.41]}}}}],
               "structure": {"dimensions": {"observation": [
                   {"values": [{"id": "2026-09"}, {"id": "2026-10"}]}]}}}
        fed = {"refRates": [{"effectiveDate": "2026-11-25", "percentRate": 3.95}]}
        def fake_get(url, timeout):
            return mock.Mock(json=lambda: ecb if "ecb" in url else fed)
        with mock.patch.object(overnight.requests, "get", fake_get):
            overnight.download_all(log=lambda *_: None)
            overnight.download_all(log=lambda *_: None)   # again: no duplicates
        self.assertEqual(ReferenceRate.objects.filter(currency="EUR").count(), 2)
        self.assertEqual(ReferenceRate.objects.get(currency="EUR", date=date(2026, 10, 1)).rate_pct,
                         D("2.4100"))
        self.assertEqual(ReferenceRate.objects.get(currency="USD").rate_pct, D("3.95"))


class ChartLocaleTests(TestCase):
    def test_coordinates_have_a_decimal_point_in_italian(self):
        from django.template import Context, Template
        chart = charts.line_chart([(date(2024, 1, 31), D("1000")), (date(2024, 2, 29), D("1500.5"))])
        with translation.override("it"):
            out = Template("{% for h in c.hits %}{{ h.cx }} {{ h.cy }} {% endfor %}"
                           "{% for t in c.ticks %}{{ t.y }} {% endfor %}").render(Context({"c": chart}))
        self.assertNotIn(",", out)
        self.assertIn(".", out)

    def test_bar_chart_too(self):
        rep = reports.YearReport(2024, "EUR", 12, [], reports.CategoryLine(None),
                                 [D("0")] * 12, [D("0")] * 12, [D("0")] * 12, [])
        rep.uncategorised.months[0] = D("-123.45")
        chart = charts.spending_chart(rep)
        self.assertIsInstance(chart["bars"][0].x, str)
        self.assertIsInstance(chart["band_h"], str)


class AccountLookAndCurrencyTests(Base):
    def post_account(self, **extra):
        data = {"name": "Fineco", "visibility": "shared", "color": "#e34948", "sort_order": "1",
                "show_on_overview": "on", "is_active": "on", "owner": self.me.pk, "kind": "bank",
                "currency": "EUR", "bank_ref": "", "opening_balance": "0",
                "opening_date": "2026-01-01"}
        data.update(extra)
        return self.client.post(reverse("account_edit", args=[self.fineco.pk]), data)

    def test_colour_only_when_switched_on_and_shared(self):
        self.login()
        self.post_account()                         # "Use a colour" left off
        self.fineco.refresh_from_db()
        self.assertEqual((self.fineco.color, self.fineco.visibility), ("", "shared"))
        self.post_account(use_color="on")
        self.fineco.refresh_from_db()
        self.assertEqual(self.fineco.color, "#e34948")
        resp = self.client.get(reverse("home"))
        self.assertContains(resp, "--acc:#e34948")
        self.assertContains(resp, reverse("account_edit", args=[self.fineco.pk]))

    def test_new_account_owner_defaults_to_admin(self):
        self.login()
        resp = self.client.post(reverse("account_new"), {
            "name": "Joint", "visibility": "shared", "sort_order": "1", "is_active": "on",
            "show_on_overview": "on", "kind": "bank", "currency": "THB", "opening_balance": "0",
            "opening_date": "2026-01-01"})
        self.assertRedirects(resp, reverse("accounts"))
        joint = Account.objects.get(name="Joint")
        self.assertEqual((joint.owner, joint.visibility), (self.me, "shared"))

    def test_currency_choice_is_kept_everywhere(self):
        from .models import Profile
        FxRate.objects.create(date=date(2020, 1, 1), base="EUR", quote="THB", rate=D("36"))
        self.login()
        self.client.get(reverse("reports"), {"currency": "THB"})
        self.assertEqual(Profile.objects.get(user=self.me).display_currency, "THB")
        self.assertEqual(self.client.get(reverse("pnl")).context["target"], "THB")
        self.assertEqual(self.client.get(reverse("net_worth")).context["target"], "THB")
        self.client.get(reverse("pnl"), {"currency": "nonsense"})
        self.assertEqual(Profile.objects.get(user=self.me).display_currency, "THB")
