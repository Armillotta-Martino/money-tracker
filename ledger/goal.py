"""The net worth goal of a user (Net worth page), "financial freedom": the
amount that pays the monthly spending for good at the withdrawal rate.

Everything is in today's money: the net worth grows at the return above
inflation, compounded monthly, and the savings are added every month (as
"Invested" on the FIRE page). Two lines:

- the goal itself: spending x 12 / withdrawal rate, or an amount typed;
- "relax a bit": the net worth that becomes the goal by the date chosen without
  saving anything more, goal / (1 + real return) ^ years left. It rises towards
  the goal as the date gets nearer.

Measured in the goal's own currency, so that the dates do not depend on the
currency the page shows; the amounts are then converted at today's rate."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from . import fx
from .networth import month_end

MONTH_DAYS = Decimal("30.4375")
MIN_PACE_DAYS = 90          # less history than this says nothing about the pace
MAX_MONTHS = 600            # the projection stops after 50 years
MORE_MONTHS = 24            # drawn after the last date that matters


@dataclass
class Plan:
    """What the projection assumes. Rates as fractions: 0.07."""
    nominal: float = 0.0
    inflation: float = 0.0
    withdrawal: float = 0.04
    saving: Decimal = Decimal("0")      # a month, in the goal's currency

    @property
    def real(self):
        return (1 + self.nominal) / (1 + self.inflation) - 1

    @property
    def real_pct(self):
        return self.real * 100

    @property
    def nominal_pct(self):
        return self.nominal * 100

    @property
    def inflation_pct(self):
        return self.inflation * 100

    @property
    def withdrawal_pct(self):
        return self.withdrawal * 100


def plan_of(goal, today):
    """The plan of a goal; what it leaves empty comes from the FIRE page.
    Raises fx.RateNotFound when the savings there (EUR) cannot be converted."""
    from . import fire
    from .models import FireSettings
    saved = FireSettings.objects.filter(user_id=goal.user_id).first()
    values = fire.settings_with_defaults(saved.simulator if saved else {})

    def rate(value, low, high):
        return max(low, min(high, fire.number(value))) / 100
    if goal.saving is not None:
        saving = goal.saving
    else:
        # This year's savings, or those of the next year with one.
        years = sorted(y for y in values["_savings"] if y >= today.year)
        saving = Decimal(str(values["_savings"][years[0]])) if years else Decimal("0")
        if saving:
            saving = (saving * fx.rate_on("EUR", goal.currency, today)).quantize(fx.CENT)
    return Plan(nominal=rate(values["ret"], -50, 50), inflation=rate(values["infl"], 0, 50),
                withdrawal=(float(goal.withdrawal) if goal.withdrawal
                            else fire.number(values["s1wr"]) or 4) / 100,
                saving=saving)


@dataclass
class Progress:
    amount: Decimal
    current: Decimal                    # the net worth today
    percent: int                        # rounded down: 100 only when reached
    left: Decimal
    by: date | None = None
    needed: Decimal | None = None       # savings a month to be there in time
    pace: Decimal | None = None         # a month, measured
    pace_months: int = 0                # over how many months
    plan: Plan = field(default_factory=Plan)
    saving: Decimal = Decimal("0")      # a month, in the plan
    pays: Decimal = Decimal("0")        # a month, from the net worth of today
    pays_goal: Decimal = Decimal("0")   # a month, from the goal
    expected: date | None = None        # when the plan reaches the goal
    too_far: bool = False               # growing, but more than 50 years
    future: Decimal | None = None       # the goal in the money of `future_on`
    future_on: date | None = None
    relax: Decimal | None = None        # "relax a bit" today
    relax_percent: int = 0
    relaxed: bool = False
    relax_on: date | None = None        # when the plan gets to that line
    relax_at: Decimal | None = None     # ... and with how much
    path: list = field(default_factory=list)        # [(date, net worth)] of the plan
    relax_path: list = field(default_factory=list)  # [(date, amount)] until `by`
    status: str = ""                    # reached, late, ontrack, behind or ""

    @property
    def bar(self):
        return max(0, min(100, self.percent))

    def convert(self, rate):
        for name in ("amount", "current", "left", "needed", "pace", "saving", "pays",
                     "pays_goal", "future", "relax", "relax_at"):
            value = getattr(self, name)
            if value is not None:
                setattr(self, name, (value * rate).quantize(fx.CENT))
        for name in ("path", "relax_path"):
            setattr(self, name, [(d, v * rate) for d, v in getattr(self, name)])
        return self


def pace_start(first, today):
    """The day the pace is measured from: 12 months ago, or the first day
    with data; None when that is too recent."""
    start = max(first, month_end(today.year - 1, today.month))
    return start if (today - start).days >= MIN_PACE_DAYS else None


def measure(goal, valuer, now, first):
    """Progress of `goal` for the net worth `now` (networth.NetWorth of today),
    in the currency of the valuer. `first`: the first day with data. None when
    there is no exchange rate for the goal's currency."""
    today = now.on_date
    since = pace_start(first, today)
    try:
        def in_goal(nw):
            return (nw.total_eur * fx.rate_on("EUR", goal.currency, nw.on_date)).quantize(fx.CENT)
        shown = fx.rate_on(goal.currency, valuer.target, today)
        p = progress(goal, in_goal(now), today, plan=plan_of(goal, today),
                     before=in_goal(valuer.at(since)) if since else None, before_date=since)
    except fx.RateNotFound:
        return None
    return p.convert(shown)


def month_after(today, n):
    """The day `n` months from today: today itself, then the ends of the months."""
    if not n:
        return today
    y, m = divmod(today.month - 1 + n, 12)
    return month_end(today.year + y, m + 1)


def _money(x):
    return Decimal(str(x)).quantize(fx.CENT)


def progress(goal, current, today, plan=None, before=None, before_date=None):
    """Progress towards `goal` with a net worth of `current`. `before`: the net
    worth on `before_date`, to measure the pace. All in the goal's currency."""
    plan = plan or Plan()
    amount = goal.amount
    left = max(Decimal("0"), amount - current)
    p = Progress(amount=amount, current=current, left=left, by=goal.by, plan=plan,
                 saving=plan.saving,
                 percent=int(current * 100 // amount) if current > 0 else 0)
    p.pays = _money(max(0.0, float(current)) * plan.withdrawal / 12)
    p.pays_goal = _money(float(amount) * plan.withdrawal / 12)
    if before is not None and before_date is not None and before_date < today:
        months = Decimal((today - before_date).days) / MONTH_DAYS
        p.pace = ((current - before) / months).quantize(fx.CENT)
        p.pace_months = round(months)
    _project(p, float(current), float(amount), float(plan.saving), today)
    if not left:
        p.status = "reached"
    elif goal.by and goal.by < today:
        p.status = "late"
    elif goal.by:
        p.status = "ontrack" if p.expected and p.expected <= goal.by else "behind"
    return p


def _project(p, current, amount, saving, today):
    """The plan month by month, the two lines and when it crosses them."""
    grow = 1 + p.plan.real
    monthly = grow ** (1 / 12)
    until = None                        # months left to the date
    if p.by and p.by >= today:
        until = (p.by.year - today.year) * 12 + p.by.month - today.month

    def relax(n):
        return amount / monthly ** (until - n)

    # Money that loses to inflation never becomes the goal by itself.
    has_relax = until is not None and p.plan.real > 0
    if has_relax:
        p.relax = _money(relax(0))
        p.relaxed = current >= relax(0)
        p.relax_percent = int(max(0.0, current) * 100 // relax(0))
    if until is not None:
        n = max(until, 1)               # in the last month all of it, not more
        growth = monthly ** n
        parts = (growth - 1) / (monthly - 1) if abs(monthly - 1) > 1e-9 else n
        p.needed = _money(max(0.0, (amount - current * growth) / parts))

    value, reached, values = current, 0 if current >= amount else None, [current]
    crossed = 0 if p.relaxed else None
    for n in range(1, MAX_MONTHS + 1):
        value = value * monthly + saving if value > 0 else value + saving
        values.append(value)
        # Half a cent of tolerance: the needed savings land on the goal.
        if reached is None and value >= amount - 0.5:
            reached = n
        if has_relax and crossed is None and n <= until and value >= relax(n) - 0.5:
            crossed = n
    if reached:
        p.expected = month_after(today, reached)
    p.too_far = reached is None and values[-1] > values[0]
    if crossed:
        p.relax_on, p.relax_at = month_after(today, crossed), _money(values[crossed])
    future = until if until is not None else reached
    if future:
        p.future_on = month_after(today, future)
        p.future = _money(amount * (1 + p.plan.inflation) ** (future / 12))
    matters = [m for m in (reached, until) if m is not None]
    last = min(MAX_MONTHS, max(matters) + MORE_MONTHS) if matters else 360
    p.path = [(month_after(today, n), _money(v)) for n, v in enumerate(values[:last + 1])]
    if has_relax:
        p.relax_path = [(month_after(today, n), _money(relax(n)))
                        for n in range(min(until, last) + 1)]
