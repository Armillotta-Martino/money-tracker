"""Trades and assets became their own pages (Operations, Assets). Who could
not see Net worth does not see them either."""

from django.db import migrations


def forwards(apps, schema_editor):
    Profile = apps.get_model("ledger", "Profile")
    for p in Profile.objects.all():
        hidden = list(p.hidden_pages or [])
        if "net_worth" in hidden:
            for key in ("operations", "assets"):
                if key not in hidden:
                    hidden.append(key)
            p.hidden_pages = hidden
            p.save(update_fields=["hidden_pages"])


class Migration(migrations.Migration):
    dependencies = [("ledger", "0022_import_suggested_description")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
