"""The columns setting (columns.py) on every table that has it: hiding any
column leaves headings, rows and totals lined up."""

import re
from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import columns
from .models import (Account, CapitalGainEntry, Category, FxRate, Instrument, Price, Profile,
                     Trade, Transaction)

User = get_user_model()


class EveryTableTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.bank = Account.objects.create(name="Fineco", currency="EUR", owner=self.me)
        nflx = Instrument.objects.create(name="NETFLIX", currency="USD", kind="cfd")
        today = date.today()
        for d in (date(2023, 1, 1), date(today.year, 1, 1)):
            FxRate.objects.create(date=d, base="EUR", quote="USD", rate=D("1.25"))
        for d, side, price, closed, paired in (
                (date(2024, 1, 10), "buy", "100", date(2024, 1, 20), True),
                (date(2024, 1, 20), "sell", "110", None, True),
                (date(2024, 2, 10), "buy", "100", None, False)):           # still open
            Trade.objects.create(account=self.bank, instrument=nflx, date=d, side=side,
                                 quantity=D("10"), price=D(price), fx_rate=D("1.25"),
                                 counter_value_eur=D("10") * D(price) / D("1.25"),
                                 margin_pct=D("20"), closed_on=closed, paired=paired)
        Price.objects.create(instrument=nflx, date=today, close=D("150"))
        CapitalGainEntry.objects.create(account=self.bank, date=date(today.year - 1, 6, 1),
                                        taxable=D("-100"), losses_used=0, tax=0,
                                        losses_left=D("100"))
        food = Category.objects.create(name_en="Food")
        cafe = Category.objects.create(name_en="Cafe", parent=food)
        for category in (cafe, None):
            Transaction.objects.create(account=self.bank, date=date(today.year, 1, 1),
                                       amount=D("-5"), original_amount=D("-5"),
                                       original_currency="EUR", category=category,
                                       created_by=self.me)
        self.client.force_login(self.me)

    def rows(self, table):
        """The number of cells of each row of the (first) table after its setting."""
        page = self.client.get(reverse(columns.page_of(table)))
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        after = re.split(rf'id="columns-{table}\d*"', html, maxsplit=1)
        self.assertEqual(len(after), 2, f"no setting for {table}")
        body = after[1][after[1].index("<table"):after[1].index("</table>")]
        return [len(re.findall(r"<t[hd]\b", r)) for r in re.findall(r"<tr\b.*?</tr>", body, re.S)
                if "colspan" not in r]

    def test_hiding_any_column_keeps_the_rows_lined_up(self):
        profile = Profile.objects.get(user=self.me)
        for table, (_page, cols) in columns.TABLES.items():
            keys = {c[0] for c in cols}
            columns.save(profile, table, keys)
            full = self.rows(table)
            self.assertGreater(len(full), 1, f"{table}: no rows to check")
            self.assertEqual(len(set(full)), 1, f"{table}: {full}")
            for key in keys:
                with self.subTest(table=table, hidden=key):
                    columns.save(profile, table, keys - {key})
                    now = self.rows(table)
                    self.assertEqual(len(set(now)), 1, now)
                    self.assertEqual(now[0], full[0] - (12 if key == "months" else 1))

    def test_each_table_is_saved_by_itself_and_comes_back_to_it(self):
        resp = self.client.post(reverse("table_columns"), {
            "table": "pnl_years", "query": "currency=EUR", "action": "save", "col": ["net"]})
        self.assertRedirects(resp, reverse("pnl") + "?currency=EUR#columns-pnl_years",
                             fetch_redirect_response=False)
        profile = Profile.objects.get(user=self.me)
        self.assertEqual([k for k, on in columns.shown(profile, "pnl_years").items() if on], ["net"])
        self.assertTrue(all(columns.shown(profile, "pnl_closed").values()))
        # FIRE has its table once per scenario: back to the same one.
        resp = self.client.post(reverse("table_columns"), {
            "table": "fire", "nr": "1", "query": "s=1", "action": "reset"})
        self.assertEqual(resp.url, reverse("fire") + "?s=1#columns-fire1")
