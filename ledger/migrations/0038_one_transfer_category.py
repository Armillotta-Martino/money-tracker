"""One transfer category: Banks › Giroconto.

Until now there were two categories for money moved between own accounts:
Banks › Movement ("Trasferimenti", from the Google Sheets) and Banks ›
Between own accounts ("Giroconto tra conti propri", made by the app when a
pair was linked). Both were left out of income and spending, so no total
changes. The Sheets' one is kept (it has the history), renamed, and gets
everything that pointed to the other ones: movements, rules, import
previews, budgets and expected payments.
"""

from django.db import migrations

NAMES = {
    "name_en": "Transfer between own accounts",
    "name_it": "Giroconto",
    "name_th": "โอนระหว่างบัญชีตัวเอง",
    "icon": "🔁",
}
POINTING = ["Transaction", "Rule", "ImportLine", "Budget", "ExpectedPayment"]


def merge(apps, schema_editor):
    Category = apps.get_model("ledger", "Category")
    banks = Category.objects.filter(parent=None, name_en="Banks").first()
    if banks is None:
        return
    found = list(Category.objects.filter(parent=banks, is_internal_transfer=True).order_by("pk"))
    if not found:
        return
    keep = next((c for c in found if c.name_en == "Movement"), None)
    if keep is None:
        keep = max(found, key=lambda c: (apps.get_model("ledger", "Transaction").objects
                                         .filter(category=c).count(), -c.pk))
    others = [c for c in found if c.pk != keep.pk]
    for model in POINTING:
        apps.get_model("ledger", model).objects.filter(category__in=others).update(category=keep)
    for c in others:
        c.delete()
    for field, value in NAMES.items():
        setattr(keep, field, value)
    keep.counts_as_spending = False
    keep.save()


class Migration(migrations.Migration):

    dependencies = [
        ("ledger", "0037_tags"),
    ]

    operations = [
        migrations.RunPython(merge, migrations.RunPython.noop),
    ]
