"""Trades in another currency saved with an exchange rate of 1 (the old
default of the form):
their dollars counted as euros in Profit and loss. They get the rate of
their day (ECB data), and their counter value in EUR again."""

from decimal import Decimal

from django.db import migrations


def _rate(FxRate, ccy, day):
    direct = (FxRate.objects.filter(base="EUR", quote=ccy, date__lte=day)
              .order_by("-date").values_list("rate", flat=True).first())
    if direct is not None:
        return direct
    inverse = (FxRate.objects.filter(base=ccy, quote="EUR", date__lte=day)
               .order_by("-date").values_list("rate", flat=True).first())
    return Decimal("1") / inverse if inverse else None


def fix_rates(apps, schema_editor):
    Trade = apps.get_model("ledger", "Trade")
    FxRate = apps.get_model("ledger", "FxRate")
    for t in (Trade.objects.filter(fx_rate=1).exclude(instrument__currency="EUR")
              .select_related("instrument")):
        rate = _rate(FxRate, t.instrument.currency, t.date)
        if not rate:
            continue
        t.fx_rate = rate.quantize(Decimal("0.000001"))
        t.counter_value_eur = (t.quantity * t.price * t.instrument.multiplier
                               / t.fx_rate).quantize(Decimal("0.01"))
        t.save(update_fields=["fx_rate", "counter_value_eur"])


class Migration(migrations.Migration):

    dependencies = [("ledger", "0041_tax_year_figures")]

    operations = [migrations.RunPython(fix_rates, migrations.RunPython.noop)]
