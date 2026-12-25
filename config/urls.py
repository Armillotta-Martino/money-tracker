from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from ledger.forms import LockoutAuthenticationForm

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", auth_views.LoginView.as_view(authentication_form=LockoutAuthenticationForm),
         name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("ledger.urls")),
]
