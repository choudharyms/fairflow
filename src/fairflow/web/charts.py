"""Server-generated SVG charts for the Web_App.

Each function returns one inline ``<svg>`` element as ``markupsafe.Markup``:

* ``allocation_chart``: horizontal stacked bars per Farmer (water granted for
  Essential_Demand, water granted beyond it, and an outline for Water_Demand).
* ``timeline_chart``: pump slots per Farmer over the hours of the cycle, with
  Power_Windows in the background and optional Outage intervals shaded on top.
* ``score_chart``: Under_Service_Score bars from 0 to 1 per Farmer.

Every chart has a ``viewBox`` and ``width="100%"`` so it scales to its
container (Req 11.13), a ``<title>`` and ``<desc>`` referenced by
``aria-labelledby``, and no external resources or scripts (Req 11.14). All
text, including Farmer names, goes through ``markupsafe.escape``. Elements
carry CSS classes (``axis``, ``bar-essential``, ``bar-extra``, ``bar-demand``,
``bar-score``, ``window``, ``slot``, ``outage``, ``label``) so the stylesheet
can restyle them; default colours are presentation attributes, which any CSS
rule overrides. Output is deterministic: rows are sorted by Farmer identifier
and coordinates are rounded to two decimals.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence

from markupsafe import Markup, escape

from fairflow.scenarios import CycleResult, Outage

__all__ = ["allocation_chart", "timeline_chart", "score_chart"]

# Layout, in viewBox units.
LABEL_WIDTH = 170.0
RIGHT_MARGIN = 20.0
TOP_MARGIN = 34.0  # room for the legend
ROW_HEIGHT = 26.0
BAR_HEIGHT = 16.0
AXIS_HEIGHT = 40.0
MAX_LABEL_CHARS = 22

# Default colours; app.css may override them through the CSS classes.
COLOR_TEXT = "#222222"
COLOR_AXIS = "#888888"
COLOR_GRID = "#e3e3e3"
COLOR_ESSENTIAL = "#2f6f4f"
COLOR_EXTRA = "#8cc084"
COLOR_DEMAND = "#555555"
COLOR_SCORE = "#c0712b"
COLOR_WINDOW = "#fff4cc"
COLOR_SLOT = "#1f6fb4"
COLOR_OUTAGE = "#d62728"

MINUTES_PER_HOUR = 60.0
MINUTES_PER_DAY = 1440.0


# --------------------------------------------------------------------------- helpers


def _n(value: float) -> str:
    """Format a coordinate with at most two decimals and no trailing zeros."""
    text = f"{round(float(value), 2):.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _vol(value: float) -> str:
    """Format a volume in cubic metres for labels and tooltips."""
    if abs(value) < 100:
        return f"{value:,.1f} m³"
    return f"{value:,.0f} m³"


def _name(names: Mapping[str, str], farmer_id: str) -> str:
    return names.get(farmer_id) or farmer_id


def _short(text: str) -> str:
    return text if len(text) <= MAX_LABEL_CHARS else text[: MAX_LABEL_CHARS - 1] + "…"


def _nice_step(span: float, target: int = 5) -> float:
    """A 1, 2, or 5 times a power of ten step giving about ``target`` ticks."""
    if span <= 0:
        return 1.0
    raw = span / target
    power = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 5, 10):
        if raw <= factor * power:
            return factor * power
    return 10 * power


def _ticks(max_value: float) -> tuple[list[float], float]:
    """Tick values from 0 and the axis maximum (a whole number of steps)."""
    step = _nice_step(max_value)
    count = max(1, math.ceil(max_value / step - 1e-9))
    return [i * step for i in range(count + 1)], count * step


def _tick_label(value: float) -> str:
    if value == int(value):
        return f"{int(value):,}"
    return f"{value:g}"


def _svg(kind: str, width: float, height: float, title: str, desc: str, body: Sequence[str]) -> Markup:
    """Wrap ``body`` (already escaped SVG fragments) in an accessible ``<svg>`` root."""
    content = "".join(body)
    digest = hashlib.sha1(f"{title}\n{desc}\n{content}".encode("utf-8")).hexdigest()[:8]
    base = f"{kind}-{digest}"
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" class="chart chart-{kind}" '
        f'viewBox="0 0 {_n(width)} {_n(height)}" width="100%" '
        f'preserveAspectRatio="xMinYMin meet" role="img" '
        f'aria-labelledby="{base}-title {base}-desc" '
        f'font-family="system-ui, sans-serif" font-size="12" fill="{COLOR_TEXT}">',
        f'<title id="{base}-title">{escape(title)}</title>',
        f'<desc id="{base}-desc">{escape(desc)}</desc>',
        content,
        "</svg>",
    ]
    return Markup("".join(parts))


def _text(x: float, y: float, text: str, *, cls: str, anchor: str = "start", extra: str = "") -> str:
    return (
        f'<text class="{cls}" x="{_n(x)}" y="{_n(y)}" text-anchor="{anchor}"{extra}>'
        f"{escape(text)}</text>"
    )


def _rect(x: float, y: float, w: float, h: float, *, cls: str, attrs: str, tooltip: str | None = None) -> str:
    head = f'<rect class="{cls}" x="{_n(x)}" y="{_n(y)}" width="{_n(max(0.0, w))}" height="{_n(h)}" {attrs}'
    if tooltip is None:
        return head + "/>"
    return f"{head}><title>{escape(tooltip)}</title></rect>"


def _value_axis(
    x0: float, plot_width: float, top: float, bottom: float, ticks: Sequence[float], axis_max: float,
    label: str, fmt=_tick_label,
) -> list[str]:
    """Vertical grid lines, a baseline, tick labels, and an axis title below the plot."""
    out = ['<g class="axis">']
    for tick in ticks:
        x = x0 + plot_width * (tick / axis_max if axis_max > 0 else 0.0)
        out.append(
            f'<line class="grid" x1="{_n(x)}" y1="{_n(top)}" x2="{_n(x)}" y2="{_n(bottom)}" '
            f'stroke="{COLOR_GRID}"/>'
        )
        out.append(_text(x, bottom + 14, fmt(tick), cls="tick", anchor="middle"))
    out.append(
        f'<line class="baseline" x1="{_n(x0)}" y1="{_n(bottom)}" x2="{_n(x0 + plot_width)}" '
        f'y2="{_n(bottom)}" stroke="{COLOR_AXIS}"/>'
    )
    out.append(_text(x0 + plot_width / 2, bottom + 32, label, cls="axis-title", anchor="middle"))
    out.append("</g>")
    return out


def _legend(items: Sequence[tuple[str, str, str]], x: float = LABEL_WIDTH) -> list[str]:
    """A one-line legend of (css class, colour attributes, label) swatches."""
    out = ['<g class="legend">']
    for cls, attrs, label in items:
        out.append(_rect(x, 8, 12, 12, cls=f"swatch {cls}", attrs=attrs))
        out.append(_text(x + 17, 18, label, cls="legend-label"))
        x += 30 + 7 * len(label)
    out.append("</g>")
    return out


def _row_label(y_mid: float, label: str) -> str:
    return _text(LABEL_WIDTH - 8, y_mid + 4, _short(label), cls="label", anchor="end")


# --------------------------------------------------------------------------- allocation chart


def allocation_chart(result: CycleResult, names: Mapping[str, str], width: float = 720.0) -> Markup:
    """Stacked horizontal bars of essential and extra water per Farmer.

    The darker segment is water granted towards Essential_Demand
    (``min(total, essential)``), the lighter segment the water granted beyond
    it, and an outline marks the Farmer's Water_Demand.
    """
    allocations = sorted(result.allocation.allocations, key=lambda a: a.farmer_id)
    title = f"Allocation for cycle {result.cycle_id}"
    plot_width = width - LABEL_WIDTH - RIGHT_MARGIN

    if not allocations:
        height = TOP_MARGIN + ROW_HEIGHT + AXIS_HEIGHT
        body = [_text(width / 2, TOP_MARGIN + ROW_HEIGHT / 2, "No farmers", cls="empty", anchor="middle")]
        return _svg("allocation", width, height, title, "No farmers in this cycle.", body)

    max_value = max(max(a.demand, a.total) for a in allocations)
    ticks, axis_max = _ticks(max_value if max_value > 0 else 1.0)
    scale = plot_width / axis_max
    bottom = TOP_MARGIN + ROW_HEIGHT * len(allocations)

    body = _legend(
        [
            ("bar-essential", f'fill="{COLOR_ESSENTIAL}"', "Essential granted"),
            ("bar-extra", f'fill="{COLOR_EXTRA}"', "Beyond essential"),
            ("bar-demand", f'fill="none" stroke="{COLOR_DEMAND}"', "Water demand"),
        ]
    )
    body += _value_axis(LABEL_WIDTH, plot_width, TOP_MARGIN, bottom, ticks, axis_max, "Volume (m³)")

    for i, a in enumerate(allocations):
        name = _name(names, a.farmer_id)
        essential_granted = min(a.total, a.essential)
        extra = max(0.0, a.total - essential_granted)
        y = TOP_MARGIN + i * ROW_HEIGHT + (ROW_HEIGHT - BAR_HEIGHT) / 2
        tooltip = (
            f"{name}: {_vol(a.total)} granted of {_vol(a.demand)} demand "
            f"({_vol(essential_granted)} essential, {_vol(extra)} beyond)"
        )
        body.append('<g class="row">')
        body.append(f"<title>{escape(tooltip)}</title>")
        body.append(_row_label(y + BAR_HEIGHT / 2, name))
        body.append(
            _rect(LABEL_WIDTH, y, essential_granted * scale, BAR_HEIGHT,
                  cls="bar-essential", attrs=f'fill="{COLOR_ESSENTIAL}"')
        )
        body.append(
            _rect(LABEL_WIDTH + essential_granted * scale, y, extra * scale, BAR_HEIGHT,
                  cls="bar-extra", attrs=f'fill="{COLOR_EXTRA}"')
        )
        body.append(
            _rect(LABEL_WIDTH, y, a.demand * scale, BAR_HEIGHT, cls="bar-demand",
                  attrs=f'fill="none" stroke="{COLOR_DEMAND}" stroke-width="1"')
        )
        body.append("</g>")

    desc = (
        f"Water granted per farmer, split into essential and extra volume, against water demand. "
        f"Capacity {_vol(result.allocation.capacity)}, binding constraint "
        f"{result.allocation.binding_constraint}."
    )
    return _svg("allocation", width, bottom + AXIS_HEIGHT, title, desc, body)


# --------------------------------------------------------------------------- timeline chart


def _clock(minutes: float) -> str:
    total = int(round(minutes))
    return f"{total // 60:02d}:{total % 60:02d}"


def _interval_label(start: float, end: float) -> str:
    """``Day d hh:mm–hh:mm`` with the end day shown only when it differs."""
    day = int(start // MINUTES_PER_DAY)
    offset = day * MINUTES_PER_DAY
    start_text = f"Day {day + 1} {_clock(start - offset)}"
    if end - offset <= MINUTES_PER_DAY:
        return f"{start_text}–{_clock(end - offset)}"
    end_day = int(end // MINUTES_PER_DAY)
    end_offset = end_day * MINUTES_PER_DAY
    if end == end_offset:  # exactly midnight: show 24:00 of the previous day
        end_day -= 1
        end_offset -= MINUTES_PER_DAY
    return f"{start_text}–Day {end_day + 1} {_clock(end - end_offset)}"


def timeline_chart(
    result: CycleResult,
    names: Mapping[str, str],
    outages: Sequence[Outage] = (),
    width: float = 960.0,
) -> Markup:
    """Pump slots per Farmer over the hours of the cycle.

    Power_Windows are drawn as background bands, every slot is a rectangle
    with a tooltip, and each Outage is shaded on top, clipped to the cycle.
    """
    farmer_ids = sorted(result.demands)
    horizon_min = max(0.0, float(result.config.cycle_days) * MINUTES_PER_DAY)
    horizon_h = horizon_min / MINUTES_PER_HOUR
    plot_width = width - LABEL_WIDTH - RIGHT_MARGIN
    rows = max(1, len(farmer_ids))
    top = TOP_MARGIN
    bottom = top + ROW_HEIGHT * rows
    scale = plot_width / horizon_min if horizon_min > 0 else 0.0

    def x_of(minutes: float) -> float:
        return LABEL_WIDTH + min(max(minutes, 0.0), horizon_min) * scale

    body = _legend(
        [
            ("window", f'fill="{COLOR_WINDOW}" stroke="{COLOR_AXIS}" stroke-width="0.5"', "Power window"),
            ("slot", f'fill="{COLOR_SLOT}"', "Pump slot"),
            ("outage", f'fill="{COLOR_OUTAGE}" fill-opacity="0.3"', "Outage"),
        ]
    )

    # Power_Window bands.
    body.append('<g class="windows">')
    for w in sorted(result.config.windows, key=lambda w: (w.start, w.end)):
        if w.end <= 0 or w.start >= horizon_min:
            continue
        body.append(
            _rect(x_of(w.start), top, x_of(w.end) - x_of(w.start), bottom - top, cls="window",
                  attrs=f'fill="{COLOR_WINDOW}"',
                  tooltip=f"Power window: {_interval_label(w.start, w.end)}")
        )
    body.append("</g>")

    # Day ticks, labelled in hours from the cycle start.
    days = math.ceil(horizon_min / MINUTES_PER_DAY - 1e-9) if horizon_min > 0 else 0
    day_step = max(1, math.ceil(days / 14)) if days else 1
    tick_days = list(range(0, days + 1, day_step))
    if days and tick_days[-1] != days:
        tick_days.append(days)
    body.append('<g class="axis">')
    for d in tick_days:
        hours = min(d * 24.0, horizon_h)
        x = x_of(hours * MINUTES_PER_HOUR)
        body.append(
            f'<line class="grid" x1="{_n(x)}" y1="{_n(top)}" x2="{_n(x)}" y2="{_n(bottom)}" '
            f'stroke="{COLOR_GRID}"/>'
        )
        body.append(_text(x, bottom + 14, f"{_tick_label(round(hours, 2))} h", cls="tick", anchor="middle"))
    body.append(
        f'<line class="baseline" x1="{_n(LABEL_WIDTH)}" y1="{_n(bottom)}" '
        f'x2="{_n(LABEL_WIDTH + plot_width)}" y2="{_n(bottom)}" stroke="{COLOR_AXIS}"/>'
    )
    body.append(
        _text(LABEL_WIDTH + plot_width / 2, bottom + 32, "Hours from cycle start", cls="axis-title", anchor="middle")
    )
    body.append("</g>")

    # One row per Farmer with its slots.
    row_of = {fid: i for i, fid in enumerate(farmer_ids)}
    slots = sorted(result.schedule.slots, key=lambda s: (s.farmer_id, s.start, s.end))
    for fid in farmer_ids:
        y = top + row_of[fid] * ROW_HEIGHT
        body.append(_row_label(y + ROW_HEIGHT / 2, _name(names, fid)))
    body.append('<g class="slots">')
    for slot in slots:
        row = row_of.get(slot.farmer_id)
        if row is None:
            continue
        y = top + row * ROW_HEIGHT + (ROW_HEIGHT - BAR_HEIGHT) / 2
        x = x_of(slot.start)
        body.append(
            _rect(x, y, max(1.0, x_of(slot.end) - x), BAR_HEIGHT, cls="slot", attrs=f'fill="{COLOR_SLOT}"',
                  tooltip=f"{_name(names, slot.farmer_id)}: {_interval_label(slot.start, slot.end)}, "
                  f"{_vol(slot.volume)}")
        )
    body.append("</g>")
    if not slots:
        body.append(
            _text(LABEL_WIDTH + plot_width / 2, top + (bottom - top) / 2 + 4, "No pump slots",
                  cls="empty", anchor="middle")
        )

    # Outage shading on top.
    shown = 0
    body.append('<g class="outages">')
    for outage in sorted(outages, key=lambda o: (o.start, o.end)):
        start, end = max(outage.start, 0.0), min(outage.end, horizon_min)
        if end <= start:
            continue
        shown += 1
        body.append(
            _rect(x_of(start), top, x_of(end) - x_of(start), bottom - top, cls="outage",
                  attrs=f'fill="{COLOR_OUTAGE}" fill-opacity="0.3"',
                  tooltip=f"Outage: {_interval_label(outage.start, outage.end)}")
        )
    body.append("</g>")

    title = f"Pump schedule for cycle {result.cycle_id}"
    desc = (
        f"{len(result.schedule.slots)} pump slots for {len(farmer_ids)} farmers over "
        f"{_tick_label(round(horizon_h, 2))} hours"
        + (f", with {shown} outage interval(s) shaded." if shown else ".")
    )
    return _svg("timeline", width, bottom + AXIS_HEIGHT, title, desc, body)


# --------------------------------------------------------------------------- score chart


def score_chart(scores: Mapping[str, float], names: Mapping[str, str], width: float = 720.0) -> Markup:
    """Horizontal bars of each Farmer's Under_Service_Score on a 0 to 1 axis."""
    farmer_ids = sorted(scores)
    title = "Under-service scores"
    plot_width = width - LABEL_WIDTH - RIGHT_MARGIN
    rows = max(1, len(farmer_ids))
    bottom = TOP_MARGIN + ROW_HEIGHT * rows

    body = _value_axis(
        LABEL_WIDTH, plot_width, TOP_MARGIN, bottom, [0.0, 0.25, 0.5, 0.75, 1.0], 1.0,
        "Under-service score (0 to 1)", fmt=lambda v: f"{v:g}",
    )
    if not farmer_ids:
        body.append(
            _text(LABEL_WIDTH + plot_width / 2, TOP_MARGIN + ROW_HEIGHT / 2 + 4, "No farmers",
                  cls="empty", anchor="middle")
        )
    for i, fid in enumerate(farmer_ids):
        value = float(scores[fid])
        clamped = min(1.0, max(0.0, value)) if math.isfinite(value) else 0.0
        name = _name(names, fid)
        y = TOP_MARGIN + i * ROW_HEIGHT + (ROW_HEIGHT - BAR_HEIGHT) / 2
        body.append('<g class="row">')
        body.append(_row_label(y + BAR_HEIGHT / 2, name))
        body.append(
            _rect(LABEL_WIDTH, y, clamped * plot_width, BAR_HEIGHT, cls="bar-score",
                  attrs=f'fill="{COLOR_SCORE}"', tooltip=f"{name}: score {clamped:.2f}")
        )
        body.append("</g>")

    desc = f"Under-service score for {len(farmer_ids)} farmers; higher means less water than the network average."
    return _svg("score", width, bottom + AXIS_HEIGHT, title, desc, body)
