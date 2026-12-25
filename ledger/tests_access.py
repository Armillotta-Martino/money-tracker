"""Page access per user (set by the admin) and admin-only pages."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import widgets
from .models import Account, Profile

User = get_user_model()


class PageAccessTests(TestCase):
    def setUp(self):
        self.me = User.objects.create_user("alex", password="pw-test-123456", is_staff=True)
        self.her = User.objects.create_user("partner", password="pw-test-123456")
        Account.objects.create(name="Joint", currency="THB", owner=self.me,
                               visibility=Account.SHARED)

    def hide(self, *keys):
        Profile.objects.filter(user=self.her).update(hidden_pages=list(keys))

    def test_everything_visible_by_default(self):
        self.client.login(username="partner", password="pw-test-123456")
        for name in ("home", "transactions", "net_worth", "pnl", "reports", "accounts"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_hidden_page_redirects_and_leaves_the_menu(self):
        self.hide("net_worth", "operations", "assets", "pnl")
        self.client.login(username="partner", password="pw-test-123456")
        for name in ("net_worth", "assets", "trades", "pnl"):
            resp = self.client.get(reverse(name))
            self.assertRedirects(resp, reverse("home"), msg_prefix=name)
        home = self.client.get(reverse("home"))
        self.assertNotContains(home, 'href="/net-worth/"')
        self.assertNotContains(home, 'href="/profit-loss/"')
        self.assertContains(home, 'href="/transactions/"')

    def test_hidden_overview_goes_to_the_first_allowed_page(self):
        self.hide("home", "add")
        self.client.login(username="partner", password="pw-test-123456")
        self.assertRedirects(self.client.get(reverse("home")), reverse("transactions"))
        self.assertNotEqual(self.client.post(reverse("add_parse"), {"text": "x 1"}).status_code, 200)

    def test_everything_hidden_leaves_the_profile(self):
        from .access import PAGES
        self.hide(*PAGES)
        self.client.login(username="partner", password="pw-test-123456")
        self.assertRedirects(self.client.get(reverse("home")), reverse("profile"))
        self.assertEqual(self.client.get(reverse("profile")).status_code, 200)

    def test_admin_is_never_limited(self):
        Profile.objects.filter(user=self.me).update(hidden_pages=["net_worth"])
        self.client.login(username="alex", password="pw-test-123456")
        self.assertEqual(self.client.get(reverse("net_worth")).status_code, 200)

    def test_users_page(self):
        self.client.login(username="partner", password="pw-test-123456")
        self.assertEqual(self.client.get(reverse("users")).status_code, 404)
        self.client.login(username="alex", password="pw-test-123456")
        self.assertContains(self.client.get(reverse("users")), "partner")
        # Everything ticked except FIRE and Profit and loss; she can still log in.
        from .access import PAGES
        data = {f"page_{self.her.pk}_{k}": "1" for k in PAGES if k not in ("fire", "pnl")}
        data[f"active_{self.her.pk}"] = "1"
        self.assertRedirects(self.client.post(reverse("users"), data), reverse("users"))
        self.her.refresh_from_db()
        self.assertEqual(sorted(self.her.profile.hidden_pages), ["fire", "pnl"])
        self.assertTrue(self.her.is_active)
        # Unticking "can log in" blocks her; the admin can never lock himself out.
        data.pop(f"active_{self.her.pk}")
        self.client.post(reverse("users"), data)
        self.her.refresh_from_db()
        self.me.refresh_from_db()
        self.assertFalse(self.her.is_active)
        self.assertTrue(self.me.is_active)

    def test_widget_without_net_worth(self):
        self.hide("net_worth")
        _obj, raw = widgets.new_key(self.her, "phone")
        data = self.client.get(reverse("api_summary"), {"key": raw}).json()
        self.assertIsNone(data["net_worth"])
        self.assertIn("month_spending", data)
