"""Request middleware: the app speaks the language of the logged-in user's
profile, and exchange rates are read once per page view (FxCacheMiddleware).
(Page access per user is in ledger/access.py.)
"""

from django.utils import translation

from .models import Profile


class UserLanguageMiddleware:
    """Show the app in the language chosen in the user's profile."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            profile, _ = Profile.objects.get_or_create(user=request.user)
            translation.activate(profile.language)
            request.LANGUAGE_CODE = profile.language
        return self.get_response(request)


class FxCacheMiddleware:
    """Exchange rates read once per page view (ledger/fx.py, `cached`)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from . import fx
        with fx.cached():
            return self.get_response(request)
