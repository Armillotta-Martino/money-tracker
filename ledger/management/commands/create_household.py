"""Create the two users: the admin and a second user.

Run once on the Raspberry Pi:
    docker compose exec app python manage.py create_household

Each password is typed by its owner (hidden input, asked twice) and checked
against the password rules in settings. With --no-input the users get no
usable password; set it later with:  python manage.py changepassword <name>
"""

import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from ledger.models import Profile


class Command(BaseCommand):
    help = "Create (or update) the admin user and the second user with their preferences."

    def add_arguments(self, parser):
        parser.add_argument("--admin", default="alex", help="Admin username")
        parser.add_argument("--admin-language", default="it", choices=["en", "it", "th"])
        parser.add_argument("--admin-currency", default="EUR")
        parser.add_argument("--partner", default="partner", help="Second user's username")
        parser.add_argument("--partner-language", default="en", choices=["en", "it", "th"])
        parser.add_argument("--partner-currency", default="EUR")
        parser.add_argument("--no-input", action="store_true",
                            help="Do not ask for passwords (set them later with changepassword)")

    def handle(self, *args, **o):
        people = [
            (o["admin"], True, o["admin_language"], o["admin_currency"]),
            (o["partner"], False, o["partner_language"], o["partner_currency"]),
        ]
        User = get_user_model()
        for username, is_admin, language, currency in people:
            user, created = User.objects.get_or_create(username=username)
            user.is_staff = user.is_superuser = is_admin
            if created:
                if o["no_input"]:
                    user.set_unusable_password()
                else:
                    user.set_password(self._ask_password(user))
            user.save()
            Profile.objects.update_or_create(
                user=user, defaults={"language": language, "display_currency": currency})
            role = "admin" if is_admin else "user"
            state = "created" if created else "updated (password unchanged)"
            self.stdout.write(self.style.SUCCESS(
                f"{username}: {role}, language {language}, currency {currency} – {state}"))

    def _ask_password(self, user):
        for _attempt in range(3):
            first = getpass.getpass(f"Password for {user.username}: ")
            second = getpass.getpass("Again: ")
            if first != second:
                self.stderr.write("The two passwords are different, try again.")
                continue
            try:
                validate_password(first, user)
            except ValidationError as e:
                self.stderr.write(" ".join(e.messages))
                continue
            return first
        raise CommandError(f"No valid password for {user.username}.")
