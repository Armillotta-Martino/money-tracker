"""Tags: free labels on movements (Thailand, Australia, a trip, a project).

A movement can have several tags, and a tag can cover any category, so "how
much did we spend in Australia" is the spending of the movements tagged
Australia: Transactions › filter by tag shows the movements with their
total, the Tags page shows every tag's total and the categories inside it.

Tags are shared by everybody; the totals count only the movements the
viewer can see. A user sees the tags of the movements they can see and the
ones they made (the admin sees all); only the admin and the tag's creator
may rename, merge or delete it, since it changes movements of others. Names
are unique ignoring case: typing "thailand" reuses "Thailand".

Ways to tag:
- the movement's Edit page (a list of names separated by commas);
- a tag's page: *Tag the movements from … to …* (a trip), optionally only
  some accounts; transfers between own accounts are left out;
- Review: tick movements (or all matching the filters), *Add tag*.
"""

from django.db import transaction as db
from django.db.models import Q

from .models import Tag, Transaction


def visible(user):
    """The tags the user sees: on a movement they can see, or made by them."""
    if user.is_staff:
        return Tag.objects.all()
    seen = Transaction.objects.visible_to(user).values("pk")
    return Tag.objects.filter(Q(transactions__in=seen) | Q(created_by=user)).distinct()


def can_manage(user, tag):
    """Rename, merge, delete: they change everybody's movements."""
    return user.is_staff or (tag.created_by_id is not None and tag.created_by_id == user.id)


def clean_name(name):
    return " ".join((name or "").split())[:40]


def get_or_create(name, user=None):
    """The tag called `name` (ignoring case), created when new. None for an
    empty name."""
    name = clean_name(name)
    if not name:
        return None
    tag = Tag.objects.filter(name__iexact=name).first()
    return tag or Tag.objects.create(name=name, created_by=user)


def parse(text, user=None):
    """Tags from "Thailand, Trip 2026" (commas or semicolons)."""
    seen, out = set(), []
    for part in (text or "").replace(";", ",").split(","):
        tag = get_or_create(part, user)
        if tag and tag.pk not in seen:
            seen.add(tag.pk)
            out.append(tag)
    return out


def as_text(tags):
    return ", ".join(t.name for t in tags)


@db.atomic
def add(tag, movements):
    """Add `tag` to these movements. Returns how many got it now."""
    through = Transaction.tags.through
    have = set(through.objects.filter(tag=tag, transaction__in=movements)
               .values_list("transaction_id", flat=True))
    new = [through(tag=tag, transaction_id=pk)
           for pk in movements.values_list("pk", flat=True) if pk not in have]
    through.objects.bulk_create(new)
    return len(new)


def tag_range(user, tag, start, end, accounts):
    """Tag every movement the user may change from `start` to `end` on these
    accounts, transfers between own accounts left out (a trip)."""
    from .views import TRANSFER_Q
    qs = (Transaction.objects.filter(account__in=accounts, date__gte=start, date__lte=end)
          .exclude(TRANSFER_Q))
    return add(tag, qs)
