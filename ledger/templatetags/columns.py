"""The columns a person chose for a table (ledger/columns.py)."""

from django import template

from ledger import columns

register = template.Library()


def _profile(context):
    """The person's Profile, read once per request."""
    from ledger.models import Profile
    request = context["request"]
    if not hasattr(request, "_columns_profile"):
        request._columns_profile = Profile.objects.get(user=request.user)
    return request._columns_profile


@register.simple_tag(takes_context=True)
def columns_of(context, table):
    return columns.shown(_profile(context), table)


@register.inclusion_tag("ledger/_columns.html", takes_context=True)
def column_picker(context, table, query=None, nr=""):
    """`query`: where to come back to (default: the page's own address);
    `nr`: which one, when the page has the table several times (FIRE)."""
    return {
        "request": context["request"], "csrf_token": context.get("csrf_token"),
        "table": table, "nr": nr, "options": columns.options(_profile(context), table),
        "query": context["request"].GET.urlencode() if query is None else query,
    }
