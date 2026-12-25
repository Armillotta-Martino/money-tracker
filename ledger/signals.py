"""A Profile for every new user; translation of a movement's texts after it
is saved (in the background, see ledger/translate.py).
"""

from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Profile


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_profile(sender, instance, created, **kwargs):
    if created:
        Profile.objects.get_or_create(user=instance)


@receiver(post_save, sender="ledger.Transaction")
def translate_movement(sender, instance, **kwargs):
    """Translate the description and note for the other languages, in the
    background (see ledger/translate.py). Imports use bulk_create, which sends
    no signal: the translate_texts command catches those up."""
    from . import translate
    fields = kwargs.get("update_fields")
    if fields is not None and not {"description", "note", "bank_description"} & set(fields):
        return                           # e.g. only the category or the confirmed mark changed
    if not translate.enabled():
        return
    source = ""
    profile = getattr(instance.created_by, "profile", None) if instance.created_by_id else None
    if profile and not instance.import_batch_id and not instance.source:
        source = profile.language        # typed by a person in their own language
    translate.ensure_later(instance.description or instance.bank_description, instance.note,
                           translate.bank_text(instance), source=source)
