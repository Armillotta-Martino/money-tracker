"""Password guessing: the login is locked for a while after too many wrong
passwords, on the login page and on /admin/."""

from django.core.cache import cache
from django.urls import reverse

from . import security
from .tests_pages import Base


class LoginLockTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()

    def try_login(self, password, username="alex", address="203.0.113.7", url=None):
        return self.client.post(url or reverse("login"),
                                {"username": username, "password": password},
                                HTTP_CF_CONNECTING_IP=address)

    def test_locked_after_five_wrong_passwords_even_with_the_right_one(self):
        for _ in range(security.MAX_PER_USER):
            self.assertEqual(self.try_login("wrong").status_code, 200)
        with self.assertLogs("django.security.login", "WARNING"):
            resp = self.try_login("pw-test-123456")                     # the right password
        self.assertContains(resp, "Too many wrong passwords")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_admin_login_is_locked_too(self):
        for _ in range(security.MAX_PER_USER):
            self.try_login("wrong")
        with self.assertLogs("django.security.login", "WARNING"):
            self.try_login("pw-test-123456", url="/admin/login/")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_good_login_clears_the_count_and_other_users_are_free(self):
        for _ in range(security.MAX_PER_USER - 1):
            self.try_login("wrong")
        self.assertEqual(self.try_login("pw-test-123456").status_code, 302)
        self.client.logout()
        for _ in range(security.MAX_PER_USER - 1):
            self.try_login("wrong")
        self.assertEqual(self.try_login("pw-test-123456").status_code, 302)  # count was reset
        self.client.logout()
        for _ in range(security.MAX_PER_USER):
            self.try_login("wrong")
        self.assertEqual(self.try_login("pw-test-123456", username="partner",
                                        address="198.51.100.9").status_code, 302)

    def test_one_address_trying_many_usernames(self):
        for n in range(security.MAX_PER_ADDRESS):
            self.try_login("wrong", username=f"guess{n}")
        with self.assertLogs("django.security.login", "WARNING"):
            resp = self.try_login("pw-test-123456", username="partner")
        self.assertContains(resp, "Too many wrong passwords")

    def test_sessions_of_the_old_backend_still_work(self):
        from django.contrib.auth import BACKEND_SESSION_KEY
        self.client.force_login(self.me, backend="django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.client.session[BACKEND_SESSION_KEY],
                         "django.contrib.auth.backends.ModelBackend")
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)
