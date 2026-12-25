"""Work taxes became their own page. Who could not see Net worth (no taxes of
their own to estimate) does not see it either; the admin can switch it on."""

from django.db import migrations


def forwards(apps, schema_editor):
    Profile = apps.get_model("ledger", "Profile")
    for p in Profile.objects.all():
        hidden = list(p.hidden_pages or [])
        if "net_worth" in hidden and "work_taxes" not in hidden:
            p.hidden_pages = hidden + ["work_taxes"]
            p.save(update_fields=["hidden_pages"])


class Migration(migrations.Migration):
    dependencies = [("ledger", "0024_tax_settings")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
