"""Protection against password guessing (the site is public through the
Cloudflare tunnel).

After MAX_PER_USER wrong passwords for one username, or MAX_PER_ADDRESS from
one address, within WINDOW seconds, every login for it is refused for WINDOW
seconds - also with the right password, so guessing gains nothing. It works
for the login page and /admin/ (the authentication backend refuses), and the
login page says why. Each lock is a security warning in the error log.

The counters live in the shared cache (a file cache on the Pi, so both web
workers see the same numbers).
"""

import logging

from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.dispatch import receiver

log = logging.getLogger("django.security.login")

MAX_PER_USER = 5
MAX_PER_ADDRESS = 20
WINDOW = 15 * 60


def client_address(request):
    """The visitor's address: Cloudflare puts it in CF-Connecting-IP (the app
    itself only sees the tunnel)."""
    if request is None:
        return ""
    meta = request.META
    return (meta.get("HTTP_CF_CONNECTING_IP")
            or meta.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
            or meta.get("REMOTE_ADDR", ""))


def _keys(request, username):
    keys = []
    if username:
        keys.append(f"login-fail:user:{username.strip().lower()}")
    address = client_address(request)
    if address:
        keys.append(f"login-fail:addr:{address}")
    return keys


def locked(request, username):
    for key in _keys(request, username):
        limit = MAX_PER_USER if ":user:" in key else MAX_PER_ADDRESS
        if cache.get(key, 0) >= limit:
            return True
    return False


def refused(request, username):
    """True (and a security warning in the log) when this login is locked."""
    if not locked(request, username):
        return False
    log.warning("Login refused, too many wrong passwords: user %r from %s",
                username, client_address(request))
    return True


class LockoutBackend(ModelBackend):
    """The normal username / password check, refused while locked."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if refused(request, username):
            raise PermissionDenied("locked")
        return super().authenticate(request, username=username, password=password, **kwargs)


@receiver(user_login_failed)
def count_failure(sender, credentials, request=None, **kwargs):
    for key in _keys(request, credentials.get("username", "")):
        try:
            count = cache.incr(key)
        except ValueError:                    # first failure in the window
            cache.set(key, 1, WINDOW)
            count = 1
        limit = MAX_PER_USER if ":user:" in key else MAX_PER_ADDRESS
        if count == limit:
            log.warning("Login locked for %d minutes after %d wrong passwords: %s",
                        WINDOW // 60, limit, key.split(":", 2)[2])


@receiver(user_logged_in)
def reset_on_success(sender, request, user, **kwargs):
    cache.delete(f"login-fail:user:{user.get_username().strip().lower()}")
