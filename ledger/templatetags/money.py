"""Template filters for amounts.

    {% load money %}
    {{ value|exact }}   2 decimals as usual (1,234.50); more only when the
                        amount has them, up to 8 (0.12345 ETH)
    {{ value|spent }}   spending: −1,234.50, or +50.00 when refunds were more
    {{ value|signed }}  +1,234.50 / −1,234.50
"""

from decimal import Decimal, InvalidOperation

from django import template
from django.template.defaultfilters import floatformat

register = template.Library()


@register.filter
def exact(value):
    if value is None or value == "":
        return ""
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return value
    places = max(2, -d.normalize().as_tuple().exponent) if d else 2
    return floatformat(d, f"{min(places, 8)}g")


@register.filter
def spent(value, places=2):
    """Spending as shown: −1,234.50 when money went out, +50.00 when refunds
    were more than the spending, 0 when nothing. `spent:0` without decimals."""
    if not value:
        return "0"
    sign = "−" if value > 0 else "+"
    return f"{sign}{floatformat(abs(value), f'{places}g')}"


@register.filter
def signed(value, places=2):
    """+1,234.50 / −1,234.50 / 0 (a real minus sign). `signed:0` without decimals."""
    if not value:
        return "0"
    sign = "+" if value > 0 else "−"
    return f"{sign}{floatformat(abs(value), f'{places}g')}"
