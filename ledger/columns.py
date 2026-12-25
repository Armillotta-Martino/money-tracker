"""The columns each person chose to see in a table (the collapsed "Columns"
above it), kept on their Profile.

Only the optional columns are listed here: the others are always shown. To
make another table adjustable, add it to TABLES and, in its template:

    {% load columns %}
    {% column_picker "pnl_years" %}              the setting, above the table
    {% columns_of "pnl_years" as cols %}         then {% if cols.fees %}<td>…
"""

from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

# {table: (URL name of its page, [(key, label, shown unless the person says otherwise)])}
TABLES = {
    "review": ("review", [
        ("account", _("Account"), True),
        ("who", _("Who spent it"), True),
        ("bank", _("Bank text"), False),
        ("note", _("Note"), False),
        ("balance", _("Balance"), True),
        ("checked", _("Confirmed balance"), True),
        ("original", _("Original"), True),
    ]),
    "reports_year": ("reports", [
        ("months", _("Months"), True),
        ("total", _("Total"), True),
        ("average", _("Average"), True),
    ]),
    "positions": ("net_worth", [
        ("lots", _("Lots"), True),
        ("avg_price", _("Avg. price"), True),
        ("price", _("Price"), True),
        ("margin", _("Margin"), True),
        ("pl", _("Profit / loss"), True),
        ("overnight", _("Overnight / night"), True),
        ("value", _("Value"), True),
    ]),
    "pnl_years": ("pnl", [
        ("trades", _("Trades"), True),
        ("realised", _("Realised P/L"), True),
        ("dividends", _("Dividends"), True),
        ("fees", _("Fees"), True),
        ("before_tax", _("Before taxes"), True),
        ("fineco", "Fineco", True),
        ("taxes", _("Taxes"), True),
        ("net", _("Net"), True),
        ("of_nw", _("% of net worth"), True),
        ("bar", _("Bar chart"), True),
    ]),
    "pnl_losses": ("pnl", [
        ("loss", _("Loss"), True),
        ("used", _("Used"), True),
        ("left", _("Left"), True),
        ("expires", _("Expires"), True),
    ]),
    "pnl_loss_years": ("pnl", [
        ("made", _("New losses"), True),
        ("used", _("Used against gains"), True),
        ("expired", _("Expired"), True),
        ("saved", _("Tax saved"), True),
    ]),
    "pnl_instruments": ("pnl", [
        ("trades", _("Trades"), True),
        ("realised", _("Realised"), True),
        ("costs", _("Fees and dividends"), True),
        ("open", _("Open"), True),
        ("total", _("Total"), True),
    ]),
    "pnl_closed": ("pnl", [
        ("closed", _("Closed"), True),
        ("lots", _("Lots"), True),
        ("prices", _("Open → close"), True),
        ("price", _("Price"), True),
        ("costs", _("Fees and dividends"), True),
        ("pl", "P/L", True),
    ]),
    "fire": ("fire", [
        ("phase", _("Phase"), True),
        ("cycle", _("Cycle"), True),
        ("saving", _("Saving/m"), True),
        ("start", _("Start capital"), True),
        ("pnl", _("P&L"), True),
        ("pnl_pct", format_lazy("% {}", _("P&L")), True),
        ("flow", _("Flow"), True),
        ("end", _("End capital"), True),
        ("withdrawal", _("Withdrawal/m"), True),
        ("state", _("State"), True),
    ]),
}


def page_of(table):
    return TABLES[table][0]


def shown(profile, table):
    """{key: shown?} for this person. A column added to the app later has its
    default until they choose again."""
    chosen = (profile.columns or {}).get(table, {})
    return {key: bool(chosen.get(key, default)) for key, _label, default in TABLES[table][1]}


def options(profile, table):
    """[(key, label, shown?)] for the checkboxes."""
    now = shown(profile, table)
    return [(key, label, now[key]) for key, label, _default in TABLES[table][1]]


def save(profile, table, keys):
    """Keep `keys` as the columns shown; None goes back to the defaults."""
    columns = {k: v for k, v in (profile.columns or {}).items() if k != table}
    if keys is not None:
        columns[table] = {key: key in keys for key, _label, _default in TABLES[table][1]}
    profile.columns = columns
    profile.save(update_fields=["columns"])
