"""FIRE simulator: the same calculation as fire_interattivo.html.

The money is invested with a trading strategy in two phases:

- phase 1 (aggressive) while the capital is below the threshold, phase 2
  (conservative) above it: a different yearly return in bull years;
- every N-th year is a bear year (a loss); the bull year after a bear one
  gets an extra rebound;
- every year the monthly savings of that year are added (x 12) until FIRE.

Four scenarios of monthly spending in FIRE, each with its withdrawal rate:
FIRE threshold = spending x 12 / withdrawal rate. FIRE starts in the first
year the capital at the start of the year reaches the threshold (or, with a
"stop work" year, the first year from then on with the capital reached);
from then on the yearly spending is taken out instead of the savings added.

The settings are stored per user (FireSettings.simulator) with the same keys
as fire_settings.json, so that file can be loaded as it is. Values are kept as
typed; a value that is not a number counts as 0, as in the original page.
Amounts are in EUR and rounded to whole euros like the original
(JavaScript Math.round: halves go up).
"""

import math
from dataclasses import dataclass, field

DEFAULT_SAVING = 700           # €/month for a year without a value (as the original)
MAX_YEARS = 100

DEFAULTS = {
    "p1bull": "25", "p2bull": "15", "bear": "8", "rebound": "2.5", "thresh": "100000",
    "startcap": "10000", "bearfreq": "5", "startyear": "2026", "endyear": "2060",
    "s1spend": "1500", "s1wr": "5", "s1stop": "0",
    "s2spend": "3000", "s2wr": "5", "s2stop": "0",
    "s3spend": "8000", "s3wr": "5", "s3stop": "0",
    "s4spend": "20000", "s4wr": "5", "s4stop": "0",
    # Today: the net worth invested at this yearly return, less inflation.
    "ret": "7", "infl": "2",
}
FIELDS = list(DEFAULTS)
COLORS = ["#1D9E75", "#378ADD", "#BA7517", "#C2185B"]


def js_round(x):
    """Math.round of JavaScript: .5 goes up (also for negative numbers)."""
    return math.floor(x + 0.5)


def number(value):
    """parseFloat(value) || 0."""
    try:
        x = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if math.isnan(x) else x


@dataclass
class Scenario:
    index: int
    spend: float
    wr: float
    stop_year: int | None
    fire_cap: float
    color: str


@dataclass
class Params:
    p1bull: float
    p2bull: float
    bear: float
    rebound: float
    thresh: float
    start_cap: float
    bear_freq: int
    start_year: int
    end_year: int
    savings: dict
    scenarios: list = field(default_factory=list)
    nominal_return: float = 0.07     # Today: yearly return of the money invested
    inflation: float = 0.02


def settings_with_defaults(saved):
    """The saved settings completed with the defaults (keys of fire_settings.json)."""
    saved = saved or {}
    values = {k: str(saved.get(k, v)) for k, v in DEFAULTS.items()}
    savings = {}
    for year, value in (saved.get("_savings") or {}).items():
        try:
            savings[int(year)] = number(value)
        except (TypeError, ValueError):
            continue
    values["_savings"] = savings
    return values


def params(values):
    v = {k: number(values.get(k)) for k in FIELDS}
    start = js_round(v["startyear"]) or 2026
    end = max(js_round(v["endyear"]) or 2060, start + 1)
    end = min(end, start + MAX_YEARS - 1)
    p = Params(p1bull=v["p1bull"] / 100, p2bull=v["p2bull"] / 100,
               bear=-abs(v["bear"]) / 100, rebound=v["rebound"] / 100, thresh=v["thresh"],
               start_cap=v["startcap"], bear_freq=js_round(v["bearfreq"]) or 5,
               start_year=start, end_year=end, savings=dict(values.get("_savings") or {}),
               nominal_return=v["ret"] / 100, inflation=v["infl"] / 100)
    for i in range(1, 5):
        spend, wr = v[f"s{i}spend"], v[f"s{i}wr"] / 100
        stop = js_round(v[f"s{i}stop"])
        p.scenarios.append(Scenario(
            index=i - 1, spend=spend, wr=wr, stop_year=stop if stop >= start else None,
            fire_cap=(spend * 12) / wr if spend > 0 and wr > 0 else math.inf,
            color=COLORS[i - 1]))
    return p


def cycles(n, freq):
    return ["bear" if (i + 1) % freq == 0 else "bull" for i in range(n)]


@dataclass
class Row:
    year: int
    cap: int
    cap_end: int
    pnl: int
    pct_pnl: int
    flow: float
    monthly: float
    is_bull: bool
    is_rebound: bool
    is_phase2: bool
    in_fire: bool
    is_fire_start: bool
    is_stop_row: bool
    fire_can_start: int | None
    withdrawable: int


@dataclass
class Result:
    scenario: Scenario
    rows: list
    fire_year: int | None
    fire_can_start: int | None
    final_cap: int


def simulate(sc, p):
    n = p.end_year - p.start_year + 1
    kinds = cycles(n, p.bear_freq)
    cap, prev_bear, can_start, fire_year = p.start_cap, False, None, None
    rows = []
    for i in range(n):
        year = p.start_year + i
        is_bull = kinds[i] == "bull"
        is_p2 = cap >= p.thresh
        is_rb = is_bull and prev_bear
        base = p.p2bull if is_p2 else p.p1bull
        rate = p.bear if not is_bull else (base + p.rebound if is_rb else base)
        pnl = js_round(cap * rate)
        monthly = p.savings.get(year, DEFAULT_SAVING)

        if not can_start and cap >= sc.fire_cap:
            can_start = year
        was_fire = bool(fire_year)
        if not fire_year:
            reached = cap >= sc.fire_cap
            if sc.stop_year:
                if reached and year >= sc.stop_year:
                    fire_year = year
            elif reached:
                fire_year = year

        flow = -(sc.spend * 12) if fire_year else monthly * 12
        cap_end = js_round(cap + pnl + flow)
        rows.append(Row(
            year=year, cap=cap, cap_end=cap_end, pnl=pnl, pct_pnl=js_round(rate * 100),
            flow=flow, monthly=monthly, is_bull=is_bull, is_rebound=is_rb, is_phase2=is_p2,
            in_fire=bool(fire_year), is_fire_start=not was_fire and bool(fire_year),
            is_stop_row=bool(sc.stop_year and year == sc.stop_year),
            fire_can_start=can_start, withdrawable=js_round(cap_end * sc.wr / 12)))
        cap, prev_bear = cap_end, not is_bull
    return Result(sc, rows, fire_year, can_start, cap)


def run(values):
    p = params(values)
    return p, [simulate(sc, p) for sc in p.scenarios]


# -- Showing the numbers ----------------------------------------------------------------

def short(n):
    """€13k, €1.23M, -€400 (as the original page)."""
    if n is None or (isinstance(n, float) and math.isinf(n)):
        return "∞"
    a, sign = abs(n), "-" if n < 0 else ""
    if a >= 1e6:
        return f"{sign}€{a / 1e6:.2f}M"
    if a >= 1000:
        return f"{sign}€{js_round(a / 1000)}k"
    return f"{sign}€{js_round(a)}"


def axis_label(v):
    """€1.5M, €250k (the chart axis of the original)."""
    if abs(v) >= 1e6:
        return f"€{v / 1e6:.1f}M"
    return f"€{js_round(v / 1000)}k"


def per_month(n):
    return f"€{js_round(n / 1000)}k/m" if n >= 1000 else f"€{js_round(n)}/m"


def chart(result, w=720, h=260, left=58, right=12, top=12, bottom=26):
    """Capital at the end of each year: accumulating (pale), ready but still
    working (dashed), in FIRE (strong), and the threshold (dashed line)."""
    rows, sc = result.rows, result.scenario
    n = len(rows)
    acc = [None if r.in_fire else (r.cap_end if not r.fire_can_start or r.year < r.fire_can_start
                                   else None) for r in rows]
    extra = [r.cap_end if not r.in_fire and r.fire_can_start and r.year >= r.fire_can_start
             else None for r in rows]
    fire = [r.cap_end if r.in_fire else None for r in rows]
    has_extra = bool(result.fire_can_start and result.fire_year
                     and result.fire_can_start < result.fire_year)
    if result.fire_year:                       # join the lines where one ends and the next starts
        fi = next(i for i, r in enumerate(rows) if r.year == result.fire_year)
        if fi > 0:
            (extra if has_extra else acc)[fi] = rows[fi].cap
            fire[fi - 1] = rows[fi - 1].cap_end
    if result.fire_can_start and has_extra:
        ci = next(i for i, r in enumerate(rows) if r.year == result.fire_can_start)
        if ci > 0:
            acc[ci] = rows[ci].cap

    values = [v for series in (acc, extra, fire) for v in series if v is not None] + [0]
    if math.isfinite(sc.fire_cap):
        values.append(sc.fire_cap)
    lo, hi = min(values), max(values)
    if hi == lo:
        hi = lo + 1
    from decimal import Decimal

    from .charts import _svg, nice_step
    step = float(nice_step(Decimal(str(hi - lo))))
    lo_tick = math.floor(lo / step) * step
    hi_tick = math.ceil(hi / step) * step
    plot_w, plot_h = w - left - right, h - top - bottom

    def x_of(i):
        return round(left + (plot_w * i / (n - 1) if n > 1 else plot_w / 2), 1)

    def y_of(v):
        return round(top + plot_h - (v - lo_tick) / (hi_tick - lo_tick) * plot_h, 1)

    def paths(series):
        out, current = [], []
        for i, v in enumerate(series):
            if v is None:
                if len(current) > 1:
                    out.append(current)
                current = []
            else:
                current.append(f"{x_of(i)},{y_of(v)}")
        if len(current) > 1:
            out.append(current)
        return ["M" + " L".join(points) for points in out]

    ticks = []
    v = lo_tick
    while v <= hi_tick + step / 2:
        ticks.append({"y": y_of(v), "label": axis_label(v), "zero": v == 0})
        v += step
    labels = [{"x": x_of(i), "year": r.year} for i, r in enumerate(rows)
              if r.year % 5 == 0 or i == 0]
    if len(labels) > 1 and labels[1]["x"] - labels[0]["x"] < 30:
        labels.pop(0)
    band = plot_w / max(n - 1, 1)
    hits = [{"x": round(x_of(i) - band / 2, 1), "w": round(band, 1), "cx": x_of(i),
             "cy": y_of(r.cap_end), "year": r.year, "value": short(r.cap_end)}
            for i, r in enumerate(rows)]
    return _svg({
        "w": w, "h": h, "left": left, "right": w - right, "top": top, "bottom": h - bottom,
        "label_y": h - 8, "ticks": ticks, "labels": labels, "hits": hits,
        "acc": paths(acc), "extra": paths(extra), "fire": paths(fire),
        "threshold": y_of(sc.fire_cap) if math.isfinite(sc.fire_cap) and
        lo_tick <= sc.fire_cap <= hi_tick else None,
        "has_extra": has_extra,
    })


def page(values, active=0):
    """Everything the FIRE page shows, from the saved settings."""
    p, results = run(values)
    years = range(p.start_year, p.end_year + 1)
    savings = [{"year": y, "value": _plain(p.savings.get(y, DEFAULT_SAVING)),
                "bar": min(p.savings.get(y, DEFAULT_SAVING) / 2000 * 100, 100)} for y in years]
    panels = []
    for res in results:
        sc = res.scenario
        rows = []
        for i, r in enumerate(res.rows):
            if r.in_fire:
                state = "fire"
            elif r.fire_can_start and r.year >= r.fire_can_start:
                state = "ready"
            else:
                state = "acc"
            rows.append({
                "r": r, "state": state, "alt": i % 2 == 1,
                "cycle": "bear" if not r.is_bull else ("rebound" if r.is_rebound else "bull"),
                "cap": short(r.cap), "cap_exact": _euro(r.cap),
                "pnl": short(r.pnl), "pnl_exact": _euro(r.pnl),
                "flow": ("+" if r.flow >= 0 else "") + short(r.flow),
                "flow_exact": _euro(abs(r.flow)), "flow_month": _euro(abs(r.flow) / 12),
                "cap_end": short(r.cap_end), "cap_end_exact": _euro(r.cap_end),
                "withdraw": per_month(r.withdrawable), "withdraw_exact": _euro(r.withdrawable),
                "withdraw_year": _euro(r.withdrawable * 12),
                "saving_year": _euro(r.monthly * 12), "monthly": _plain(r.monthly),
                "can_badge": r.fire_can_start == r.year and not r.is_fire_start,
            })
        panels.append({
            "i": sc.index, "sc": sc, "spend": _euro(sc.spend), "wr": f"{sc.wr * 100:.1f}",
            "fire_cap": short(sc.fire_cap), "yearly_spend": _euro(sc.spend * 12),
            "fire_year": res.fire_year, "can_start": res.fire_can_start,
            "final_cap": short(res.final_cap),
            "self_sufficient": res.final_cap > sc.fire_cap,
            "rows": rows, "chart": chart(res), "active": sc.index == active,
            "last_year": res.rows[-1].year,
        })
    return {"p": p, "panels": panels, "savings": savings, "end_year": p.end_year}


def _plain(x):
    """A number as typed in an input: 500, 2.5."""
    return str(int(x)) if float(x).is_integer() else str(x)


def _euro(x):
    """€1.234 (whole euros, thousands with a dot, as the original's it-IT)."""
    return "€" + f"{js_round(x):,}".replace(",", ".")


# -- Today: how far you are (as the previous FIRE page) --------------------------------

@dataclass
class Progress:
    label: str
    monthly_spend: float
    wr: float
    threshold: float
    progress: float | None          # 0..1+ (net worth / threshold)
    months_left: int | None         # 0 = reached; None = not growing / no threshold
    fire_date: object = None
    color: str = ""
    invested_months: int | None = None   # invested at the real return + monthly savings
    invested_date: object = None

    @property
    def percent(self):
        return None if self.progress is None else self.progress * 100

    @property
    def bar(self):
        return 0 if self.progress is None else max(0.0, min(self.progress * 100, 100))

    @property
    def years_left(self):
        return None if self.months_left is None else divmod(self.months_left, 12)

    @property
    def invested_years(self):
        return None if self.invested_months is None else divmod(self.invested_months, 12)


@dataclass
class Today:
    on_date: object
    net_worth: float
    yearly_spending: float
    monthly_growth: float
    wr: float                       # of scenario 1, for the current spending
    plans: list
    yearly_income: float = 0.0
    nominal_return: float = 0.0     # e.g. 0.07
    inflation: float = 0.0          # e.g. 0.02
    yearly_work_taxes: float = 0.0  # paid in the work tax payment categories

    @property
    def monthly_work_taxes(self):
        return self.yearly_work_taxes / 12

    @property
    def monthly_savings(self):
        """Income minus spending minus work taxes, a month on average over
        the last 12."""
        return (self.yearly_income - self.yearly_spending - self.yearly_work_taxes) / 12

    @property
    def real_return(self):
        """The return above inflation: (1 + 7%) / (1 + 2%) - 1 = 4.9%."""
        return (1 + self.nominal_return) / (1 + self.inflation) - 1

    @property
    def real_return_pct(self):
        return self.real_return * 100

    @property
    def monthly_spending(self):
        return self.yearly_spending / 12

    @property
    def wr_pct(self):
        return self.wr * 100

    @property
    def monthly_allowance(self):
        """What the money pays every month today, at the withdrawal rate."""
        return self.net_worth * self.wr / 12

    @property
    def real_wr(self):
        return self.yearly_spending / self.net_worth * 100 if self.net_worth > 0 else None

    @property
    def years_of_spending(self):
        return self.net_worth / self.yearly_spending if self.yearly_spending else None


def _add_months(d, n):
    from datetime import date
    y, m = divmod(d.month - 1 + n, 12)
    return date(d.year + y, m + 1, 1)


def _work_tax_categories(user):
    """The categories of the work tax payments (Work taxes settings)."""
    from .models import TaxSettings
    conf = TaxSettings.objects.filter(user=user).first()
    return set(conf.payment_categories.values_list("pk", flat=True)) if conf else set()


def _paid_in(rep, month, cats):
    """Money out in `cats` (primary or secondary categories) in a month of
    a yearly report."""
    total = 0.0
    for line in rep.lines:
        if line.category.pk in cats:
            total += float(line.outs[month])
            continue
        total += sum(float(child.outs[month]) for pk, child in line.children.items()
                     if pk in cats)
    return total


def invested_months(nw, threshold, real_return, monthly_savings, limit=601):
    """Months until the net worth reaches `threshold` (in today's euros) when
    it grows at `real_return` a year (compounded monthly) and the monthly
    savings are added at the end of every month. None: not within `limit`."""
    if nw >= threshold:
        return 0
    rate = (1 + real_return) ** (1 / 12) - 1 if real_return > -1 else -1
    for month in range(1, limit + 1):
        nw = nw * (1 + rate) + monthly_savings
        if nw >= threshold:
            return month
        if nw <= 0 and monthly_savings <= 0:
            return None
    return None


def _plan(label, monthly, wr, nw, growth, first_of_month, color="", real_return=None,
          monthly_savings=0.0):
    threshold = monthly * 12 / wr if monthly > 0 and wr > 0 else math.inf
    if not math.isfinite(threshold):
        return Progress(label, monthly, wr, threshold, None, None, None, color)
    progress = nw / threshold
    invested = (invested_months(nw, threshold, real_return, monthly_savings)
                if real_return is not None else None)
    extra = {"invested_months": invested,
             "invested_date": _add_months(first_of_month, invested) if invested else None}
    if nw >= threshold:
        return Progress(label, monthly, wr, threshold, progress, 0, first_of_month, color,
                        **extra)
    if growth <= 0:
        return Progress(label, monthly, wr, threshold, progress, None, None, color, **extra)
    left = math.ceil((threshold - nw) / growth)
    # The page only says "more than 50 years" after 600 months; a tiny growth can
    # even give a year no date can hold.
    when = _add_months(first_of_month, left) if left <= 12000 else None
    return Progress(label, monthly, wr, threshold, progress, left, when, color, **extra)


def today(user, p, on_date=None):
    """Net worth today (own accounts, EUR), spending of the last 12 full
    months, monthly growth of the net worth over the last 12 months, and the
    progress towards the current spending and each scenario:
        threshold = monthly spending x 12 / withdrawal rate
        progress  = net worth / threshold
        months left = (threshold - net worth) / monthly growth."""
    from datetime import date, timedelta

    from django.utils import timezone

    from . import networth, reports
    on_date = on_date or timezone.localdate()
    accounts = reports.report_accounts(user, "mine")
    valuer = networth.Valuer(user, scope="mine", target="EUR")
    nw = float(valuer.at(on_date).total)
    try:
        year_ago = on_date.replace(year=on_date.year - 1)
    except ValueError:                                   # 29 February
        year_ago = on_date - timedelta(days=365)
    growth = (nw - float(valuer.at(year_ago).total)) / 12
    spending, income, work_taxes, reps = 0.0, 0.0, 0.0, {}
    tax_cats = _work_tax_categories(user)
    this_month = date(on_date.year, on_date.month, 1)
    for i in range(1, 13):                               # the last 12 full months
        d = _add_months(this_month, -i)
        if d.year not in reps:
            reps[d.year] = reports.year_by_category(user, d.year, "EUR", accounts=accounts,
                                                    today=on_date)
        rep, m = reps[d.year], d.month - 1
        spending += float(rep.expenses[m])
        income += float(rep.income[m])
        work_taxes += _paid_in(rep, m, tax_cats)
    wr = p.scenarios[0].wr
    # Work taxes are paid while working: not spending in FIRE.
    t = Today(on_date, nw, spending - work_taxes, growth, wr, [], yearly_income=income,
              nominal_return=p.nominal_return, inflation=p.inflation,
              yearly_work_taxes=work_taxes)
    kw = {"real_return": t.real_return, "monthly_savings": t.monthly_savings}
    t.plans = [_plan("current", t.monthly_spending, wr, nw, growth, this_month, **kw)]
    t.plans += [_plan(f"s{sc.index + 1}", sc.spend, sc.wr, nw, growth, this_month, sc.color, **kw)
                for sc in p.scenarios]
    return t
