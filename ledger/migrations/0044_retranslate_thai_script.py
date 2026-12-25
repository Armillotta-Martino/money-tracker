"""Italian and English translations still in Thai script are made again: the
translator now writes Thai names in Latin letters (ai.translate_many). Only
the stored translations go; translate_texts (cron) makes them again."""

from django.db import migrations


def forget(apps, schema_editor):
    TextTranslation = apps.get_model("ledger", "TextTranslation")
    TextTranslation.objects.exclude(target="th").filter(text__regex=r"[\u0e00-\u0e7f]").delete()


class Migration(migrations.Migration):
    dependencies = [("ledger", "0043_expected_not_matches")]
    operations = [migrations.RunPython(forget, migrations.RunPython.noop)]
