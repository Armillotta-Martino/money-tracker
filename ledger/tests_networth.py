"""Net worth: assets, valuation (CFDs, crypto, tax, hidden data), price
download, parity with the Net worth sheet, Fineco trades import."""

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import charts, goal, prices, trading
from .models import (Account, Asset, CapitalGainEntry, FireSettings, FxRate, Instrument, NetWorthGoal, Price,
                     Profile, Split, TaxRate, Trade, Transaction)
from .networth import Valuer

User = get_user_model()
D = Decimal


def tx(account, d, amount):
    return Transaction.objects.create(account=account, date=d, amount=D(amount),
                                      original_amount=D(amount),
                                      original_currency=account.currency,
                                      created_by=account.owner)


class AssetTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")

    def test_depreciation_like_the_sheet(self):
        # A laptop: 800, 20% the first year, then 3%.
        a = Asset(name="Laptop", owner=self.me, purchase_date=date(2019, 12, 1),
                  price=D("800"), first_year_rate=D("20"), yearly_rate=D("3"))
        self.assertEqual(a.value(date(2019, 11, 30)), D("0"))
        self.assertEqual(a.value(date(2019, 12, 31)), D("800.00"))
        self.assertEqual(a.value(date(2020, 1, 31)), D("640.00"))
        self.assertEqual(a.value(date(2021, 6, 30)), D("620.80"))
        a.sold_on = date(2021, 7, 1)
        self.assertEqual(a.value(date(2021, 7, 31)), D("0"))


class ValuationTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me,
                                             opening_date=date(2024, 1, 1))
        tx(self.fineco, date(2024, 1, 2), "10000")
        FxRate.objects.create(date=date(2024, 1, 1), base="EUR", quote="USD", rate=D("1.25"))
        self.nflx = Instrument.objects.create(name="NETFLIX", symbol="NFLX", currency="USD",
                                              default_margin=D("20"))
        # Buy 10 at 100 USD (rate 1.25 -> 800 EUR), margin 20%.
        self.buy = Trade.objects.create(account=self.fineco, instrument=self.nflx,
                                        date=date(2024, 1, 10), side=Trade.BUY,
                                        quantity=D("10"), price=D("100"), fx_rate=D("1.25"),
                                        counter_value_eur=D("800"), margin_pct=D("20"))
        Price.objects.create(instrument=self.nflx, date=date(2024, 1, 31), close=D("150"))

    def test_cfd_is_margin_plus_profit(self):
        nw = Valuer(self.me, target="EUR").at(date(2024, 1, 31))
        [pos] = nw.positions
        self.assertEqual(pos.margin, D("160.00"))        # 10 x 100 / 1.25 x 20%
        self.assertEqual(pos.pl, D("400.00"))            # (1500 - 1000) USD / 1.25
        self.assertEqual(nw.total_eur, D("10560.00"))

    def test_tax_on_open_profit_after_losses(self):
        TaxRate.objects.create(valid_from=date(2018, 1, 1), country="Italy", rate=D("26"))
        CapitalGainEntry.objects.create(account=self.fineco, date=date(2023, 6, 1),
                                        taxable=D("-100"), losses_used=0, tax=0,
                                        losses_left=D("100"))
        nw = Valuer(self.me, target="EUR").at(date(2024, 1, 31))
        self.assertEqual(nw.tax, D("-78.00"))            # (400 - 100) x 26%

    def test_closed_trade_is_not_open(self):
        Trade.objects.create(account=self.fineco, instrument=self.nflx, date=date(2024, 1, 20),
                             side=Trade.SELL, quantity=D("10"), price=D("120"),
                             fx_rate=D("1.25"), counter_value_eur=D("960"), margin_pct=D("20"))
        trading.pair(self.nflx, self.fineco)
        self.buy.refresh_from_db()
        self.assertEqual(self.buy.closed_on, date(2024, 1, 20))
        self.assertEqual(Valuer(self.me, target="EUR").at(date(2024, 1, 31)).positions, [])

    def test_partial_close_splits_the_trade(self):
        Trade.objects.create(account=self.fineco, instrument=self.nflx, date=date(2024, 1, 20),
                             side=Trade.SELL, quantity=D("4"), price=D("120"),
                             fx_rate=D("1.25"), counter_value_eur=D("384"), margin_pct=D("20"))
        trading.pair(self.nflx, self.fineco)
        open_ = Trade.objects.filter(instrument=self.nflx, paired=False)
        self.assertEqual([t.quantity for t in open_], [D("6")])
        self.assertEqual(open_[0].counter_value_eur, D("480.00"))
        [pos] = Valuer(self.me, target="EUR").at(date(2024, 1, 31)).positions
        self.assertEqual(pos.lots, D("6"))
        self.assertEqual(pos.pl, D("240.00"))            # (900 - 600) USD / 1.25

    def test_hidden_account_is_never_in_her_net_worth(self):
        secret = Account.objects.create(name="Secret", currency="EUR", owner=self.me,
                                        visibility=Account.HIDDEN)
        tx(secret, date(2024, 1, 3), "5555")
        Asset.objects.create(name="Hidden watch", owner=self.me, visibility=Account.HIDDEN,
                             purchase_date=date(2023, 1, 1), price=D("999"),
                             first_year_rate=0, yearly_rate=0)
        mine = Valuer(self.me, scope="all", target="EUR").at(date(2024, 1, 31))
        hers = Valuer(self.her, scope="all", target="EUR").at(date(2024, 1, 31))
        self.assertEqual(mine.total_eur - hers.total_eur, D("5555") + D("999"))
        self.client.login(username="partner", password="pw-test-123456")
        for name in ("net_worth", "assets", "home"):
            resp = self.client.get(reverse(name), {"scope": "all"})
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, "Secret", msg_prefix=name)
            self.assertNotContains(resp, "Hidden watch", msg_prefix=name)

    def test_pages(self):
        self.client.login(username="alex", password="pw-test-123456")
        for name in ("net_worth", "assets", "trades", "asset_new", "home"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        resp = self.client.get(reverse("net_worth"), {"month": "2024-01", "range": "1y"})
        self.assertContains(resp, "NETFLIX")

    def test_add_trade_from_the_page_pairs_it(self):
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.post(reverse("trades"), {
            "account": self.fineco.pk, "instrument": self.nflx.pk, "date": "2024-01-25",
            "side": "sell", "quantity": "10", "price": "130", "fx_rate": "1.25"})
        self.assertRedirects(resp, reverse("trades"))
        sell = Trade.objects.get(side=Trade.SELL)
        self.assertEqual(sell.counter_value_eur, D("1040.00"))
        self.assertEqual(sell.margin_pct, D("20"))
        self.buy.refresh_from_db()
        self.assertEqual(self.buy.closed_on, date(2024, 1, 25))

    def test_partner_cannot_edit_my_asset(self):
        a = Asset.objects.create(name="Car", owner=self.me, purchase_date=date(2023, 1, 1),
                                 price=D("3000"), first_year_rate=3, yearly_rate=3)
        self.client.login(username="partner", password="pw-test-123456")
        self.assertEqual(self.client.get(reverse("asset_edit", args=[a.pk])).status_code, 404)


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class FakeSession:
    def __init__(self, data):
        self.data = data

    def get(self, *args, **kwargs):
        return FakeResponse(self.data)


class PriceDownloadTests(TestCase):
    def test_prices_are_stored_as_traded_that_day(self):
        inst = Instrument.objects.create(name="NETFLIX", currency="USD", price_symbol="NFLX")
        # Yahoo: 1 Nov 2025 close 110 (already divided by the later 10:1 split).
        data = {"chart": {"error": None, "result": [{
            "meta": {"gmtoffset": -18000},
            "timestamp": [1762009200, 1763650800],          # 1 Nov 2025, 20 Nov 2025
            "indicators": {"quote": [{"close": [110.0, 112.5]}]},
            "events": {"splits": {"1763389800": {"date": 1763389800, "numerator": 10,
                                                 "denominator": 1}}},
        }]}}
        n = prices.update(inst, start=date(2025, 11, 1), end=date(2025, 11, 20),
                          session=FakeSession(data))
        self.assertEqual(n, 2)
        self.assertEqual(Split.objects.get(instrument=inst).ratio, D("10"))
        stored = dict(inst.prices.values_list("date", "close"))
        self.assertEqual(stored[date(2025, 11, 1)], D("1100.000000"))
        self.assertEqual(stored[date(2025, 11, 20)], D("112.500000"))

    def test_error_is_reported(self):
        inst = Instrument.objects.create(name="X", currency="USD", price_symbol="XXX")
        bad = {"chart": {"error": {"code": "Not Found"}, "result": None}}
        with self.assertRaises(prices.PriceError):
            prices.update(inst, start=date(2025, 1, 1), session=FakeSession(bad))


def titoli_file(rows):
    """A Fineco 'Movimenti Dossier Titoli' xlsx in memory (newest first)."""
    import io

    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Dossier n.: 0123456"])
    ws.append(["Intestazione Dossier: TEST"])
    ws.append([])
    ws.append(["RISULTATO RICERCA MOVIMENTI TITOLI"])
    ws.append([])
    ws.append(["Operazione", "Data valuta", "Descrizione", "Titolo", "Isin", "Segno", "Quantita",
               "Divisa", "Prezzo", "Cambio", "Controvalore", "Commissioni amministrato"])
    ws.append([])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = "Lista Titoli.xlsx"
    return buf


class FinecoTradesImportTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        self.fineco = Account.objects.create(name="Fineco", currency="EUR", owner=self.me,
                                             bank_ref="IT60X0542811101000000123456")
        self.sp = Instrument.objects.create(name="USA SP500", currency="USD", kind="future",
                                            default_margin=D("7"))
        # Open short of 8.
        self.short = Trade.objects.create(account=self.fineco, instrument=self.sp,
                                          date=date(2026, 8, 4), side=Trade.SELL, quantity=8,
                                          price=D("7700"), fx_rate=D("1.15"),
                                          counter_value_eur=D("53565.22"), margin_pct=7)
        self.rows = [
            ["06/11/2026", "06/11/2026", "Dividendo", "USA SP500", "X", " ", 4, "USD", 0,
             1.12, 1.5, 0],
            ["05/11/2026", "06/11/2026", "Compravendita future", "USA SP500", "X", "A", 4,
             "USD", 7400, 1.1218, 26386.16, 0],
            ["05/11/2026", "06/11/2026", "Compravendita future", "USA SP500", "X", "A", 8,
             "USD", 7450, 1.12255, 53093.40, 0],
            ["05/11/2026", "05/11/2026", "Dividendo", "USA SP500", "X", " ", 8, "USD", 0,
             1.12, 4.7, 0],
        ]

    def test_import_pairs_and_checks_with_dividends(self):
        from . import trade_import
        r = trade_import.import_file(titoli_file(self.rows), self.me, self.fineco)
        self.assertEqual((r.created, r.closed, r.checked, r.mismatches), (2, 1, 2, []))
        self.short.refresh_from_db()
        self.assertEqual(self.short.closed_on, date(2026, 11, 5))
        open_ = [t for t in Trade.objects.filter(instrument=self.sp) if t.is_open(date(2026, 11, 6))]
        self.assertEqual([(t.side, t.quantity) for t in open_], [("buy", D("4"))])
        self.assertEqual(open_[0].margin_pct, D("7"))
        again = trade_import.import_file(titoli_file(self.rows), self.me, self.fineco)
        self.assertEqual((again.created, again.skipped), (0, 2))

    def test_wrong_dossier_is_refused(self):
        from . import trade_import
        from .importers.base import ParseError
        self.fineco.bank_ref = "IT00X0000000000000000000001"
        self.fineco.save()
        with self.assertRaises(ParseError):
            trade_import.import_file(titoli_file(self.rows), self.me, self.fineco)

    def test_upload_from_the_page(self):
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.post(reverse("trades"), {
            "import": "1", "account": self.fineco.pk, "file": titoli_file(self.rows)})
        self.assertRedirects(resp, reverse("trades"))
        self.assertEqual(Trade.objects.count(), 3)


class GoalTests(TestCase):
    """The goal of the Net worth page (goal.py): progress, pace, the line."""

    TODAY = date(2026, 1, 31)

    def progress(self, current, before=None, by=None, saving="0", ret=0.0, infl=0.0,
                 amount="100000"):
        saved = NetWorthGoal(amount=D(amount), currency="EUR", by=by)
        plan = goal.Plan(nominal=ret, inflation=infl, withdrawal=0.03, saving=D(saving))
        return goal.progress(saved, D(current), self.TODAY, plan=plan,
                             before=None if before is None else D(before),
                             before_date=date(2025, 1, 31))

    def test_without_a_return_only_the_savings_count(self):
        p = self.progress("60000", before="48000", saving="1000")
        self.assertEqual((p.percent, p.left, p.status), (60, D("40000.00"), ""))
        self.assertAlmostEqual(p.pace, D("1000"), delta=2)
        self.assertEqual(p.pace_months, 12)
        self.assertEqual(p.expected, date(2029, 5, 31))             # 40 months
        self.assertIsNone(p.needed)
        self.assertIsNone(p.relax)                                  # no date, no line
        self.assertEqual((p.pays, p.pays_goal), (D("150.00"), D("250.00")))

    def test_the_return_counts_above_inflation(self):
        # 7% with 2% of inflation = 4.902% a year; 10,000 alone in 10 years.
        p = self.progress("10000", by=date(2036, 1, 31), ret=0.07, infl=0.02)
        self.assertAlmostEqual(p.plan.real_pct, 4.90196, places=4)
        at = dict(p.path)[date(2036, 1, 31)]
        self.assertAlmostEqual(at, D(str(round(10000 * (1.07 / 1.02) ** 10, 2))), delta=D("0.02"))
        # The goal of 100,000 in the prices of ten years later.
        self.assertAlmostEqual(p.future, D("121899.44"), delta=D("0.01"))
        self.assertEqual(p.future_on, date(2036, 1, 31))

    def test_relax_line(self):
        kw = {"by": date(2036, 1, 31), "ret": 0.07, "infl": 0.02}
        p = self.progress("10000", **kw)
        line = 100000 / (1.07 / 1.02) ** 10
        self.assertAlmostEqual(float(p.relax), line, delta=0.01)
        self.assertEqual((p.relaxed, p.relax_percent, p.relax_on), (False, 16, None))
        # It rises to the goal on the date chosen.
        self.assertEqual(p.relax_path[-1], (date(2036, 1, 31), D("100000.00")))
        # Exactly on the line, without saving anything, the goal comes in time.
        p = self.progress(str(round(line + 1)), **kw)
        self.assertTrue(p.relaxed)
        self.assertEqual((p.expected, p.status, p.needed),
                         (date(2036, 1, 31), "ontrack", D("0.00")))
        # Saving, the plan crosses it on the way, before the goal.
        p = self.progress("10000", saving="1000", **kw)
        self.assertTrue(self.TODAY < p.relax_on < p.expected < p.by)
        self.assertGreaterEqual(p.relax_at, dict(p.relax_path)[p.relax_on])
        # Money that loses to inflation never gets there alone.
        self.assertIsNone(self.progress("10000", by=date(2036, 1, 31), infl=0.02).relax)

    def test_what_is_needed_a_month(self):
        kw = {"by": date(2036, 1, 31), "ret": 0.07, "infl": 0.02}
        p = self.progress("10000", saving="100", **kw)
        self.assertEqual(p.status, "behind")
        # Saving just that much, the goal comes on that month.
        again = self.progress("10000", saving=str(p.needed), **kw)
        self.assertEqual((again.expected, again.status), (date(2036, 1, 31), "ontrack"))
        # The last month asks for what is left, not for more than that.
        self.assertEqual(self.progress("99000", by=date(2026, 1, 31)).needed, D("1000.00"))
        self.assertEqual(self.progress("60000", by=date(2025, 12, 31)).status, "late")

    def test_reached_only_when_all_of_it_is_there(self):
        self.assertEqual(self.progress("99999.99").percent, 99)
        p = self.progress("120000", before="1", by=date(2025, 1, 31))
        self.assertEqual((p.status, p.percent, p.bar, p.left), ("reached", 120, 100, D("0")))

    def test_never_reached(self):
        p = self.progress("-500", before="20000", by=date(2027, 1, 31))
        self.assertEqual((p.percent, p.bar, p.status, p.pays), (0, 0, "behind", D("0.00")))
        self.assertLess(p.pace, 0)
        self.assertIsNone(p.expected)
        self.assertFalse(p.too_far)
        self.assertTrue(self.progress("1000", saving="1").too_far)

    def test_empty_fields_come_from_the_fire_page(self):
        me = User.objects.create_user("alex", password="pw-test-123456")
        saved = NetWorthGoal(user=me, amount=D("1"), currency="EUR")
        plan = goal.plan_of(saved, self.TODAY)
        self.assertEqual((plan.nominal, plan.inflation, plan.withdrawal, plan.saving),
                         (0.07, 0.02, 0.05, D("0")))
        FireSettings.objects.create(user=me, simulator={
            "ret": "6", "infl": "3", "s1wr": "3", "_savings": {"2025": 1, "2027": 500, "2028": 9}})
        plan = goal.plan_of(saved, self.TODAY)
        self.assertEqual((plan.nominal, plan.inflation, plan.withdrawal, plan.saving),
                         (0.06, 0.03, 0.03, D("500.00")))
        saved.saving, saved.withdrawal = D("0"), D("4")
        plan = goal.plan_of(saved, self.TODAY)
        self.assertEqual((plan.withdrawal, plan.saving), (0.04, D("0")))

    def test_road_chart(self):
        history = [(date(2024, 1, 31), D("2000")), (self.TODAY, D("10000"))]
        p = self.progress("10000", by=date(2036, 1, 31), ret=0.07, infl=0.02, saving="1000")
        c = charts.road_chart(history, p)
        self.assertTrue(c["relax"] and c["relax_mark"] and c["goal_mark"])
        self.assertLess(float(c["relax_mark"]["x"]), float(c["goal_mark"]["x"]))
        self.assertGreater(float(c["relax_mark"]["y"]), float(c["goal_y"]))    # lower down
        self.assertEqual(sum(h["relax"] is not None for h in c["hits"]), 11)   # 2026 to 2036
        # One day of history, no date, a debt: still a chart.
        c = charts.road_chart([(self.TODAY, D("-500"))], self.progress("-500"))
        self.assertIsNone(c["relax"])

    def test_spending_gives_the_goal(self):
        me = User.objects.create_user("alex", password="pw-test-123456")
        acc = Account.objects.create(name="Fineco", currency="EUR", owner=me,
                                     opening_date=date(2024, 1, 1))
        tx(acc, date(2024, 1, 2), "10000")
        FireSettings.objects.create(user=me, simulator={"s1spend": "1500", "infl": "2"})
        self.client.force_login(me)
        url = reverse("net_worth_goal")
        data = {"spend": "1500", "amount": "", "currency": "EUR", "by": "2060-06",
                "withdrawal": "3", "saving": "500", "ret": "6.5", "infl": "2"}
        for bad in ({"amount": "9"}, {"spend": ""}, {"withdrawal": "0"}, {"saving": "-1"},
                    {"by": "3000-01"}, {"spend": "99999999999"}):
            self.assertEqual(self.client.post(url, data | bad).status_code, 200, bad)
        self.assertFalse(NetWorthGoal.objects.exists())
        self.assertRedirects(self.client.post(url, data), reverse("net_worth"))
        saved = NetWorthGoal.objects.get()
        self.assertEqual((saved.amount, saved.spend, saved.saving),
                         (D("600000.00"), D("1500"), D("500")))
        # The return goes to the FIRE page, and nothing else there changes.
        self.assertEqual(FireSettings.objects.get().simulator,
                         {"s1spend": "1500", "infl": "2", "ret": "6.5"})
        for lang in ("en", "it", "th"):
            Profile.objects.filter(user=me).update(language=lang)
            resp = self.client.get(reverse("net_worth"))
            self.assertContains(resp, "road-chart")
            self.assertRegex(resp.content.decode(), r'<path class="relax" d="M[\d.]+,')
        form = self.client.get(url).context["form"]
        self.assertIsNone(form["amount"].value())
        self.assertEqual(form["ret"].value(), 6.5)

    def test_the_date_is_the_same_in_every_currency(self):
        me = User.objects.create_user("alex", password="pw-test-123456")
        acc = Account.objects.create(name="Fineco", currency="EUR", owner=me,
                                     opening_date=date(2024, 1, 1))
        tx(acc, date(2024, 1, 2), "48000")
        tx(acc, date(2025, 6, 1), "12000")
        saved = NetWorthGoal(user=me, amount=D("100000"), currency="EUR", saving=D("1000"))

        def measure(target):
            valuer = Valuer(me, target=target)
            return goal.measure(saved, valuer, valuer.at(self.TODAY), date(2024, 1, 2))
        self.assertIsNone(measure("THB"))                           # no rate yet
        # The baht moves a lot in the year: that is not saving.
        FxRate.objects.create(date=date(2025, 1, 1), base="EUR", quote="THB", rate=D("30"))
        FxRate.objects.create(date=date(2026, 1, 1), base="EUR", quote="THB", rate=D("40"))
        eur, thb = measure("EUR"), measure("THB")
        self.assertTrue(eur.expected)
        self.assertEqual(thb.saving, D("40000.00"))
        self.assertEqual((eur.amount, thb.amount), (D("100000"), D("4000000")))
        self.assertEqual((eur.left, thb.left), (D("40000"), D("1600000")))
        self.assertEqual((eur.percent, thb.percent), (60, 60))
        self.assertAlmostEqual(thb.pace, eur.pace * 40)
        self.assertEqual(eur.expected, thb.expected)
        # A goal in baht, on a page in euro.
        saved.amount, saved.currency = D("4800000"), "THB"
        self.assertEqual((measure("EUR").amount, measure("EUR").percent), (D("120000"), 50))

    def test_pace_needs_three_months(self):
        self.assertEqual(goal.pace_start(date(2018, 1, 1), self.TODAY), date(2025, 1, 31))
        self.assertEqual(goal.pace_start(date(2025, 9, 1), self.TODAY), date(2025, 9, 1))
        self.assertIsNone(goal.pace_start(date(2025, 12, 1), self.TODAY))

    def test_line_on_the_chart(self):
        points = [(date(2024, 1, 31), D("1000")), (date(2024, 2, 29), D("1500"))]
        self.assertIsNone(charts.line_chart(points)["goal"])
        chart = charts.line_chart(points, goal=D("2600"))
        self.assertGreaterEqual(chart["ticks"][-1]["value"], D("2600"))
        self.assertTrue(12 <= float(chart["goal"]["y"]) < float(chart["hits"][1]["cy"]))
        self.assertGreater(float(chart["goal"]["text_y"]), 10)        # its name is not cut
        # Far above, the line would flatten the chart: left out.
        self.assertIsNone(charts.line_chart(points, goal=D("3001"))["goal"])

    def test_set_change_and_remove_it(self):
        me = User.objects.create_user("alex", password="pw-test-123456")
        her = User.objects.create_user("partner", password="pw-test-123456")
        acc = Account.objects.create(name="Fineco", currency="EUR", owner=me,
                                     opening_date=date(2024, 1, 1))
        tx(acc, date(2024, 1, 2), "10000")
        page, url = reverse("net_worth"), reverse("net_worth_goal")
        self.client.force_login(me)
        self.assertContains(self.client.get(page), "Set a goal")
        self.assertContains(self.client.get(url), "Net worth goal")
        for bad in ({"amount": "0"}, {"by": "2020-01"}):
            data = {"amount": "15000", "currency": "EUR", "by": ""} | bad
            self.assertEqual(self.client.post(url, data).status_code, 200)
        self.assertFalse(NetWorthGoal.objects.exists())
        self.assertRedirects(self.client.post(url, {"amount": "15000", "currency": "EUR",
                                                    "by": "2090-02"}), page)
        self.assertEqual(NetWorthGoal.objects.get().by, date(2090, 2, 28))
        resp = self.client.get(page)
        self.assertEqual(resp.context["goal_progress"].percent, 66)
        self.assertContains(resp, "goal-line")
        self.assertContains(resp, "February 2090")
        self.assertNotContains(resp, "Set a goal")
        # Looking at an old month, or in every language, the goal is of today.
        for lang in ("it", "th"):
            Profile.objects.filter(user=me).update(language=lang)
            resp = self.client.get(page, {"month": "2024-01"})
            self.assertEqual(resp.context["goal_progress"].current, D("10000.00"))
        Profile.objects.filter(user=me).update(language="en")
        # Changing it keeps one; the other user has their own.
        self.client.post(url, {"amount": "9000", "currency": "EUR", "by": ""})
        self.assertEqual(NetWorthGoal.objects.get().amount, D("9000"))
        self.assertContains(self.client.get(page), "Reached!")
        self.client.force_login(her)
        self.assertIsNone(self.client.get(page).context["goal"])
        self.client.post(url, {"delete": "1"})
        self.assertEqual(NetWorthGoal.objects.count(), 1)
        self.client.force_login(me)
        self.assertRedirects(self.client.post(url, {"delete": "1"}), page)
        self.assertFalse(NetWorthGoal.objects.exists())

    def test_hidden_page_hides_the_goal(self):
        her = User.objects.create_user("partner", password="pw-test-123456")
        Profile.objects.filter(user=her).update(hidden_pages=["net_worth"])
        self.client.force_login(her)
        self.client.post(reverse("net_worth_goal"), {"amount": "5", "currency": "EUR"})
        self.assertFalse(NetWorthGoal.objects.exists())
