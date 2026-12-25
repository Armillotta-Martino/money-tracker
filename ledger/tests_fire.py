"""FIRE simulator: the calculation with example settings, and the page (save, reset, per user)."""

import math

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import fire
from .models import FireSettings

User = get_user_model()

# Example settings.
MINE = {
    "p1bull": "25", "p2bull": "15", "bear": "8", "rebound": "2.5", "thresh": "100000",
    "startcap": "10000", "bearfreq": "5", "startyear": "2027", "endyear": "2060",
    "s1spend": "1200", "s1wr": "4", "s1stop": "0", "s2spend": "2500", "s2wr": "4", "s2stop": "0",
    "s3spend": "6000", "s3wr": "4", "s3stop": "0", "s4spend": "15000", "s4wr": "4", "s4stop": "0",
    "_savings": {str(y): 600 for y in range(2027, 2061)},
}


def results(values):
    _p, res = fire.run(fire.settings_with_defaults(values))
    return [(r.fire_year, r.final_cap) for r in res]


class SimulatorParityTests(TestCase):
    """Fire year and final capital of the 4 scenarios."""

    def test_my_settings(self):
        self.assertEqual(results(MINE), [(2043, 1879314), (2049, 2112635), (2058, 2720715),
                                         (None, 2995737)])

    def test_default_settings(self):
        self.assertEqual(results({}), [(2040, 1345043), (2047, 1823714), (2055, 2228188),
                                       (None, 2983833)])

    def test_stop_years_and_other_cycles(self):
        values = {**MINE, "s1stop": "2035", "s2stop": "2031", "bear": "12", "bearfreq": "3",
                  "rebound": "4", "startcap": "250000", "p2bull": "7.5"}
        self.assertEqual(results(values), [(2035, 101277), (2056, 622777), (None, 820944),
                                           (None, 820944)])

    def test_odd_values_behave_like_the_original(self):
        values = {**MINE, "s1wr": "0", "s2spend": "", "startyear": "2030", "endyear": "2029",
                  "_savings": {"2030": 2000, "2031": "x", "2045": 0}}
        self.assertEqual(results(values), [(None, 45625)] * 4)
        values = {**MINE, "startcap": "-5000", "p1bull": "3", "s4spend": "500", "s4wr": "10"}
        self.assertEqual(results(values)[0], (2051, 870482))
        self.assertEqual(results(values)[3], (2036, -94283))

    def test_year_by_year_rules(self):
        p, [first, *_] = fire.run(fire.settings_with_defaults(MINE))
        rows = {r.year: r for r in first.rows}
        # 2027: bull, phase 1: 10,000 x 25% + 600 x 12 saved.
        self.assertEqual((rows[2027].pnl, rows[2027].cap_end), (2500, 19700))
        self.assertTrue(rows[2031].is_bull is False)              # every 5th year is bear
        self.assertTrue(rows[2032].is_rebound)                    # the year after: rebound
        self.assertEqual(rows[2043].flow, -14400)                 # in FIRE: 1,200 x 12 out
        self.assertEqual(first.scenario.fire_cap, 360000)         # 14,400 / 4%
        self.assertTrue(math.isinf(fire.params(fire.settings_with_defaults(
            {**MINE, "s1wr": "0"})).scenarios[0].fire_cap))

    def test_numbers_like_the_original(self):
        self.assertEqual(fire.js_round(2.5), 3)
        self.assertEqual(fire.js_round(-2.5), -2)
        self.assertEqual(fire.short(2106309), "€2.11M")
        self.assertEqual(fire.short(13000), "€13k")
        self.assertEqual(fire.short(-400), "-€400")
        self.assertEqual(fire.per_month(5265), "€5k/m")
        self.assertEqual(fire.axis_label(1500000), "€1.5M")


class FirePageTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        self.client.login(username="alex", password="pw-test-123456")

    def form(self, **changes):
        data = {k: v for k, v in MINE.items() if k != "_savings"}
        data.update({f"sav_{y}": "600" for y in range(2027, 2061)})
        data.update(changes)
        return data

    def test_page_with_defaults(self):
        resp = self.client.get(reverse("fire"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "2040")                 # scenario 1 with the defaults
        self.assertContains(resp, 'name="sav_2026"')

    def test_recalculate_saves_my_settings(self):
        resp = self.client.post(reverse("fire"), self.form(sav_2030="1200", s="2", action="save"))
        self.assertRedirects(resp, reverse("fire") + "?s=2")
        saved = FireSettings.objects.get(user=self.me).simulator
        self.assertEqual(saved["s1wr"], "4")
        self.assertEqual(saved["_savings"]["2030"], 1200)
        resp = self.client.get(reverse("fire") + "?s=2")
        self.assertEqual(resp.context["panels"][2]["active"], True)
        self.assertContains(resp, 'value="1200"')

    def test_a_new_year_range_keeps_the_other_savings(self):
        self.client.post(reverse("fire"), self.form(sav_2030="1200", action="save"))
        self.client.post(reverse("fire"), {**self.form(), "startyear": "2035",
                                           **{f"sav_{y}": "600" for y in range(2027, 2061)},
                                           "action": "save"})
        resp = self.client.get(reverse("fire"))
        years = [s["year"] for s in resp.context["savings"]]
        self.assertEqual(years[0], 2035)
        saved = FireSettings.objects.get(user=self.me).simulator["_savings"]
        self.assertIn("2030", saved)

    def test_reset(self):
        self.client.post(reverse("fire"), self.form(action="save"))
        self.client.post(reverse("fire"), {"action": "reset"})
        self.assertEqual(FireSettings.objects.get(user=self.me).simulator, {})

    def test_each_person_has_their_own(self):
        self.client.post(reverse("fire"), self.form(s1spend="999", action="save"))
        self.client.logout()
        self.client.login(username="partner", password="pw-test-123456")
        resp = self.client.get(reverse("fire"))
        self.assertEqual(resp.context["v"]["s1spend"], "1500")

    def test_loads_a_fire_settings_json_as_it_is(self):
        FireSettings.objects.create(user=self.her, simulator=MINE)
        values = fire.settings_with_defaults(FireSettings.objects.get(user=self.her).simulator)
        self.assertEqual(values["startyear"], "2027")
        self.assertEqual(values["_savings"][2060], 600)


class TodayTests(TestCase):
    """Progress towards FIRE today, as the previous FIRE page did."""

    def setUp(self):
        from datetime import date
        from decimal import Decimal as D

        from .management.commands.seed_categories import seed
        from .models import Account, Category, Transaction
        seed()
        self.me = User.objects.create_user("alex", password="pw-test-123456")
        acc = Account.objects.create(name="Fineco", currency="EUR", owner=self.me,
                                     opening_balance=D("0"), opening_date=date(2024, 1, 1))
        bar = Category.objects.get(name_en="Bar", parent__name_en="Out")
        salary = Category.objects.get(name_en="Salary")

        def tx(d, amount, cat):
            Transaction.objects.create(account=acc, date=d, amount=D(amount),
                                       original_amount=D(amount), original_currency="EUR",
                                       category=cat, created_by=self.me)
        tx(date(2025, 6, 1), "100000", salary)     # net worth a year before: 100,000
        for m in range(1, 13):                      # Dec 2025 - Nov 2026: 1,000 a month spent
            month = 12 if m == 1 else m - 1
            tx(date(2025 if m == 1 else 2026, month, 10), "-1000", bar)
        tx(date(2026, 11, 20), "24000", salary)     # today: 112,000
        self.on = date(2026, 12, 5)

    def test_numbers(self):
        from datetime import date
        values = fire.settings_with_defaults({**MINE, "s1spend": "1000", "s1wr": "4"})
        t = fire.today(self.me, fire.params(values), on_date=self.on)
        self.assertEqual(round(t.net_worth), 112000)
        self.assertEqual(round(t.yearly_spending), 12000)
        self.assertEqual(round(t.monthly_growth), 1000)            # (112,000 - 100,000) / 12
        current, s1 = t.plans[0], t.plans[1]
        # Current spending 1,000/month at 4%: threshold 300,000; 112,000 = 37.3%.
        self.assertEqual(round(current.threshold), 300000)
        self.assertAlmostEqual(current.percent, 37.33, places=2)
        self.assertEqual(current.months_left, 188)                 # 188,000 / 1,000
        self.assertEqual(current.fire_date, date(2042, 8, 1))
        self.assertEqual(s1.label, "s1")
        self.assertEqual(round(t.monthly_allowance), 373)          # 112,000 x 4% / 12

    def test_invested_at_the_real_return(self):
        values = fire.settings_with_defaults({**MINE, "s1spend": "1000", "s1wr": "4",
                                              "ret": "7", "infl": "2"})
        t = fire.today(self.me, fire.params(values), on_date=self.on)
        self.assertAlmostEqual(t.real_return, 1.07 / 1.02 - 1)       # 4.9%
        self.assertEqual(round(t.monthly_savings), 1000)              # (24,000 - 12,000) / 12
        current = t.plans[0]
        # 0% return: the same as saving 1,000 a month, 188 months.
        self.assertEqual(fire.invested_months(112000, 300000, 0, 1000), 188)
        # 4.9% a year above inflation: much sooner.
        self.assertTrue(100 < current.invested_months < 188)
        months = current.invested_months
        rate = (1 + t.real_return) ** (1 / 12) - 1
        nw = 112000.0
        for _ in range(months):
            nw = nw * (1 + rate) + 1000
        self.assertGreaterEqual(nw, 300000)
        self.assertLess((nw - 1000) / (1 + rate), 300000)            # not one month earlier
        # Without savings the return alone still gets there; a loss never does.
        self.assertIsNotNone(fire.invested_months(112000, 300000, 0.05, 0))
        self.assertIsNone(fire.invested_months(112000, 300000, -0.05, 0))
        self.client.login(username="alex", password="pw-test-123456")
        self.client.post(reverse("fire"), {**values, "ret": "5", "infl": "3", "action": "save"})
        page = self.client.get(reverse("fire"))
        self.assertContains(page, 'name="ret" form="fire-form" value="5"')
        self.assertContains(page, "fire-invested")

    def test_work_taxes_are_not_fire_spending(self):
        from datetime import date
        from decimal import Decimal as D

        from .models import Account, Category, TaxSettings, Transaction
        taxes = Category.objects.get(name_en="Taxes", parent__name_en="Work")
        TaxSettings.objects.create(user=self.me).payment_categories.set([taxes])
        acc = Account.objects.get(name="Fineco")
        Transaction.objects.create(account=acc, date=date(2026, 6, 30), amount=D("-2400"),
                                   original_amount=D("-2400"), original_currency="EUR",
                                   category=taxes, created_by=self.me)
        values = fire.settings_with_defaults({**MINE, "s1spend": "1000", "s1wr": "4"})
        t = fire.today(self.me, fire.params(values), on_date=self.on)
        self.assertEqual(round(t.yearly_spending), 12000)        # the bar only
        self.assertEqual(round(t.yearly_work_taxes), 2400)
        self.assertEqual(round(t.monthly_savings), 800)           # (24,000 - 12,000 - 2,400) / 12
        self.assertEqual(round(t.plans[0].threshold), 300000)     # 1,000/month at 4%
        self.client.login(username="alex", password="pw-test-123456")
        self.assertContains(self.client.get(reverse("fire")), "€200/")

    def test_reached_and_not_growing(self):
        values = fire.settings_with_defaults({**MINE, "s1spend": "100", "s1wr": "4"})
        t = fire.today(self.me, fire.params(values), on_date=self.on)
        self.assertEqual(t.plans[1].months_left, 0)                # 30,000 < 112,000
        plan = fire._plan("x", 5000, 0.03, 1000, -50, self.on.replace(day=1))
        self.assertIsNone(plan.months_left)
        self.assertIsNone(fire._plan("x", 0, 0.03, 1000, 50, self.on).progress)

    def test_page_shows_it(self):
        self.client.login(username="alex", password="pw-test-123456")
        resp = self.client.get(reverse("fire"))
        self.assertContains(resp, "fire-prog-row", count=5)
        self.assertContains(resp, 'id="use-nw"')


class FarAwayTests(TestCase):
    def test_a_goal_thousands_of_years_away_has_no_date(self):
        from datetime import date
        plan = fire._plan("s1", 2000, 0.04, 100, 1, date(2026, 12, 1))
        self.assertGreater(plan.months_left, 100000)
        self.assertIsNone(plan.fire_date)
