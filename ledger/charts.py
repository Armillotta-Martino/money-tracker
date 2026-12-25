"""Geometry for the server-drawn SVG charts (no JavaScript library needed).

Colours: each of the most used primary categories has a fixed colour slot
(the colour follows the category, it never changes with its rank); all the
others are folded into "Other". The slot colours are CSS variables in
app.css, checked for colour-blind separation in light and dark mode.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, Decimal
from math import floor, log10

# Fixed colour slot per primary category (English name) – order matters.
SLOTS = ["Entertainment", "Food", "Personal", "Transportation",
         "Gifts/Donations", "Banks", "Out", "House"]
OTHER = "other"

W, H = 720, 250          # viewBox
LEFT, RIGHT, TOP, BOTTOM = 52, 8, 10, 26


def _svg(obj):
    """SVG coordinates as text with a decimal point. Django writes numbers
    in the user's language ("214,0" in Italian), which SVG does not accept."""
    if isinstance(obj, float):
        return f"{obj:.1f}"
    if isinstance(obj, dict):
        return {k: _svg(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_svg(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_svg(v) for v in obj)
    if hasattr(obj, "__dataclass_fields__"):
        for name in obj.__dataclass_fields__:
            setattr(obj, name, _svg(getattr(obj, name)))
    return obj


def slot_of(category):
    if category is None:
        return OTHER
    name = (category.parent or category).name_en
    return str(SLOTS.index(name) + 1) if name in SLOTS else OTHER


def nice_step(maximum, ticks=4):
    if maximum <= 0:
        return Decimal("1")
    raw = float(maximum) / ticks
    exp = floor(log10(raw))
    base = raw / 10 ** exp
    for nice in (1, 2, 2.5, 5, 10):
        if base <= nice:
            return Decimal(str(nice)) * Decimal(10) ** exp
    return Decimal(10) ** (exp + 1)


@dataclass
class Segment:
    slot: str
    label: str
    value: Decimal
    y: float
    height: float


@dataclass
class Bar:
    month: int               # 1..12
    x: float
    width: float
    total: Decimal
    label_x: float
    segments: list = field(default_factory=list)


def spending_chart(report):
    """Stacked bars of spending per month, one segment per colour slot."""
    lines = report.lines + [report.uncategorised]
    per_month = []
    legend = {}
    for m in range(12):
        groups = {}
        for line in lines:
            v = line.months[m]
            if v >= 0:
                continue
            slot = slot_of(line.category)
            g = groups.setdefault(slot, {"value": Decimal("0"), "names": []})
            g["value"] += -v
            g["names"].append(line.category.name if line.category else "?")
            legend[slot] = line.category.name if slot != OTHER else None
        per_month.append(groups)

    maximum = max((sum(g["value"] for g in groups.values()) for groups in per_month),
                  default=Decimal("0"))
    step = nice_step(maximum)
    n_steps = max(1, int((maximum / step).to_integral_value(rounding=ROUND_CEILING)))
    top = step * n_steps
    plot_h = H - TOP - BOTTOM
    band = (W - LEFT - RIGHT) / 12
    width = band * 0.62

    def y_of(value):
        return TOP + plot_h - float(value / top) * plot_h

    order = [str(i + 1) for i in range(len(SLOTS))] + [OTHER]
    bars = []
    for m, groups in enumerate(per_month):
        bar = Bar(month=m + 1, x=round(LEFT + band * m + (band - width) / 2, 1),
                  width=round(width, 1),
                  total=sum((g["value"] for g in groups.values()), Decimal("0")),
                  label_x=round(LEFT + band * m + band / 2, 1))
        base = Decimal("0")
        for slot in order:
            if slot not in groups:
                continue
            g = groups[slot]
            y_top, y_bottom = y_of(base + g["value"]), y_of(base)
            # 2px gap between stacked segments.
            height = max(y_bottom - y_top - 2, 0.5)
            bar.segments.append(Segment(slot, ", ".join(g["names"]), g["value"],
                                        round(y_top, 1), round(height, 1)))
            base += g["value"]
        bars.append(bar)

    ticks = [{"value": step * i, "y": round(y_of(step * i), 1)} for i in range(n_steps + 1)]
    return _svg({
        "bars": bars, "ticks": ticks,
        "legend": [{"slot": s, "name": legend[s]} for s in order if s in legend],
        "w": W, "h": H, "left": LEFT, "right": W - RIGHT,
        "baseline": round(y_of(0), 1), "label_y": H - 8,
        "band_w": round(band, 1), "band_h": round(y_of(0) - 4, 1),
    })


def line_chart(points, w=720, h=240, left=60, right=12, top=12, bottom=26, goal=None):
    """Single-series line + area chart. points: [(date, Decimal)] in order.
    goal: a value drawn as a dashed line; left out when it is more than twice
    the highest point, because the chart itself would become flat."""
    if not points:
        return None
    values = [v for _d, v in points]
    lo, hi = min(values + [Decimal("0")]), max(values + [Decimal("0")])
    if goal is not None and goal > hi * 2:
        goal = None
    if goal is not None:
        hi = max(hi, goal)
    step = nice_step(hi - lo or Decimal("1"))
    lo_tick = (lo / step).to_integral_value(rounding="ROUND_FLOOR") * step
    hi_tick = (hi / step).to_integral_value(rounding=ROUND_CEILING) * step
    if hi_tick == lo_tick:
        hi_tick = lo_tick + step
    plot_w, plot_h = w - left - right, h - top - bottom
    n = len(points)

    def x_of(i):
        return round(left + (plot_w * i / (n - 1) if n > 1 else plot_w / 2), 1)

    def y_of(v):
        return round(top + plot_h - float((v - lo_tick) / (hi_tick - lo_tick)) * plot_h, 1)

    coords = [(x_of(i), y_of(v)) for i, (_d, v) in enumerate(points)]
    line = "M" + " L".join(f"{x},{y}" for x, y in coords)
    base = y_of(max(lo_tick, Decimal("0")) if lo_tick >= 0 else Decimal("0"))
    area = f"{line} L{coords[-1][0]},{base} L{coords[0][0]},{base} Z"
    ticks = []
    v = lo_tick
    while v <= hi_tick:
        ticks.append({"value": v, "y": y_of(v), "zero": v == 0})
        v += step
    # One label per year (January), or per month when the range is short.
    labels = []
    for i, (d, _v) in enumerate(points):
        if n <= 14 or d.month == 1 or i == 0:
            labels.append({"x": x_of(i), "date": d, "year_only": n > 14})
    if n > 14 and len(labels) > 1 and labels[1]["x"] - labels[0]["x"] < 40:
        labels.pop(0)
    band = plot_w / max(n - 1, 1)
    hits = [{"x": round(x - band / 2, 1), "w": round(band, 1), "cx": x, "cy": y,
             "date": points[i][0], "value": points[i][1]} for i, (x, y) in enumerate(coords)]
    goal_line = None
    if goal is not None:
        y = y_of(goal)
        # Its name goes above the line, or below when there is no room.
        goal_line = {"value": goal, "y": y, "text_y": y - 6 if y > top + 12 else y + 15}
    return _svg({"w": w, "h": h, "left": left, "right": w - right, "line": line, "area": area,
                 "goal": goal_line,
                 "ticks": ticks, "labels": labels, "hits": hits, "label_y": h - 8,
                 "last": coords[-1], "top": top, "bottom": h - bottom})


def road_chart(history, p, w=720, h=280, left=78, right=12, top=22, bottom=26):
    """The net worth so far and, from today, the plan of the goal (p:
    goal.Progress) with its two lines. history: [(date, Decimal)] in order."""
    past = [(d, v) for d, v in history if d < p.path[0][0]] + [p.path[0]]
    first, last = past[0][0].toordinal(), p.path[-1][0].toordinal()
    values = [v for _d, v in past + p.path + p.relax_path] + [Decimal("0"), p.amount]
    # A plan that goes far above the goal must not flatten the rest.
    lo, hi = min(values), min(max(values), max([p.amount * 2] + [v for _d, v in past]))
    lo = max(lo, -hi)
    step = nice_step(hi - lo)
    lo_tick = (lo / step).to_integral_value(rounding="ROUND_FLOOR") * step
    hi_tick = (hi / step).to_integral_value(rounding=ROUND_CEILING) * step
    plot_w, plot_h = w - left - right, h - top - bottom

    def x_of(d):
        return round(left + plot_w * (d.toordinal() - first) / max(last - first, 1), 1)

    def y_of(v):
        v = max(lo_tick, min(hi_tick, v))
        return round(top + plot_h - float((v - lo_tick) / (hi_tick - lo_tick)) * plot_h, 1)

    def path(points):
        return "M" + " L".join(f"{x_of(d)},{y_of(v)}" for d, v in points)

    ticks, v = [], lo_tick
    while v <= hi_tick:
        ticks.append({"value": v, "y": y_of(v), "zero": v == 0})
        v += step
    years = range(past[0][0].year + 1, p.path[-1][0].year + 1)
    every = next(n for n in (1, 2, 5, 10, 20, 50) if len(years) / n <= 10)
    labels = [{"x": x_of(date(y, 1, 1)), "year": str(y)} for y in years if y % every == 0]

    def mark(d, v):
        x = x_of(d)
        end = x > w / 2
        return {"x": x, "y": y_of(v), "text_x": x - 8 if end else x + 8,
                "anchor": "end" if end else "start"}
    # One place to point at per year: the tables of the future are long enough.
    points = {d.year: (d, v, False) for d, v in past}
    points |= {d.year: (d, v, True) for d, v in p.path[1:]}
    band = plot_w / max(len(points), 1)
    relax = {d.year: v for d, v in p.relax_path}
    hits = [{"x": round(x_of(d) - band / 2, 1), "w": round(band, 1), "cx": x_of(d), "cy": y_of(v),
             "date": d, "value": v, "relax": relax.get(d.year) if future else None}
            for d, v, future in points.values()]
    return _svg({
        "w": w, "h": h, "left": left, "right": w - right, "top": top, "bottom": h - bottom,
        "plot_h": plot_h, "label_y": h - 8, "ticks": ticks, "labels": labels, "hits": hits,
        "past": path(past), "plan": path(p.path),
        "relax": path(p.relax_path) if len(p.relax_path) > 1 else None,
        "goal_y": y_of(p.amount), "today_x": x_of(p.path[0][0]),
        "relax_mark": mark(p.relax_on, p.relax_at) if p.relax_on else None,
        "goal_mark": mark(p.expected, p.amount) if p.expected else None,
    })
