"""Server-side SVG chart geometry helper for BizLens (zero external JS libs).

Generates exact SVG bar coordinates and axis labels for the Monthly Sales Trend
chart while keeping templates free of inline ``style=""`` attributes so the
app's strict Content-Security-Policy remains satisfied.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

from bizlens.calculations import MonthlySalesPoint, ZERO, format_money


@dataclass(frozen=True)
class ChartGridLine:
    y: float
    label: str
    is_zero: bool


@dataclass(frozen=True)
class ChartBar:
    x: float
    y: float
    width: float
    height: float
    css_class: str
    tooltip: str


@dataclass(frozen=True)
class ChartLabel:
    x: float
    y: float
    text: str


@dataclass(frozen=True)
class MonthlyChartData:
    width: int
    height: int
    plot_left: int
    plot_right: int
    zero_y: float
    gridlines: list[ChartGridLine]
    bars: list[ChartBar]
    x_labels: list[ChartLabel]


def _nice_ceil(value: Decimal) -> Decimal:
    """Round a positive Decimal up to a clean axis tick ceiling."""
    if value <= ZERO:
        return Decimal("100")
    exponent = value.adjusted()
    step = Decimal(10) ** max(0, exponent)
    scaled = value / step
    if scaled <= 1:
        nice = Decimal("1")
    elif scaled <= 2:
        nice = Decimal("2")
    elif scaled <= 5:
        nice = Decimal("5")
    else:
        nice = Decimal("10")
    return nice * step


def build_monthly_chart(
    points: Sequence[MonthlySalesPoint],
    *,
    currency_symbol: str = "$",
) -> MonthlyChartData | None:
    """Compute grouped Revenue/Profit SVG bar geometry for monthly sales points."""
    if not points:
        return None

    plot_left = 96
    plot_top = 20
    plot_bottom = 222
    plot_height = plot_bottom - plot_top
    right_pad = 24

    min_group_width = 76
    content_width = max(620, len(points) * min_group_width)
    svg_width = plot_left + content_width + right_pad
    svg_height = 264
    plot_right = svg_width - right_pad

    max_val = max(
        (max(p.revenue, p.gross_profit, ZERO) for p in points),
        default=ZERO,
    )
    min_val = min(
        (min(p.revenue, p.gross_profit, ZERO) for p in points),
        default=ZERO,
    )

    axis_max = _nice_ceil(max_val) if max_val > ZERO else Decimal("100")
    axis_min = -_nice_ceil(abs(min_val)) if min_val < ZERO else ZERO
    span = axis_max - axis_min
    if span <= ZERO:
        span = Decimal("100")

    def value_to_y(val: Decimal) -> float:
        ratio = float((axis_max - val) / span)
        return round(plot_top + ratio * plot_height, 1)

    zero_y = value_to_y(ZERO)

    # Generate 4 evenly spaced gridlines plus explicit zero line if needed
    gridlines: list[ChartGridLine] = []
    steps = 4
    for i in range(steps + 1):
        val = axis_min + (span * Decimal(i)) / Decimal(steps)
        gridlines.append(
            ChartGridLine(
                y=value_to_y(val),
                label=format_money(val, symbol=currency_symbol),
                is_zero=(val == ZERO),
            )
        )
    if not any(g.is_zero for g in gridlines):
        gridlines.append(
            ChartGridLine(y=zero_y, label=format_money(ZERO, symbol=currency_symbol), is_zero=True)
        )

    group_w = content_width / len(points)
    bar_gap = 4.0
    bar_w = round(min(28.0, max(10.0, (group_w * 0.68 - bar_gap) / 2.0)), 1)

    bars: list[ChartBar] = []
    x_labels: list[ChartLabel] = []

    for idx, pt in enumerate(points):
        center_x = plot_left + group_w * (idx + 0.5)
        rev_x = round(center_x - bar_w - bar_gap / 2.0, 1)
        prof_x = round(center_x + bar_gap / 2.0, 1)

        # Revenue bar
        rev_y_top = value_to_y(pt.revenue)
        rev_h = max(0.0, round(zero_y - rev_y_top, 1))
        if pt.revenue > ZERO and rev_h < 2.0:
            rev_h = 2.0
            rev_y_top = round(zero_y - rev_h, 1)
        rev_tip = (
            f"{pt.label} — Revenue: {format_money(pt.revenue, currency_symbol)} "
            f"({pt.order_count} order(s), {pt.units_sold} unit(s))"
        )
        bars.append(
            ChartBar(
                x=rev_x,
                y=rev_y_top,
                width=bar_w,
                height=rev_h,
                css_class="chart-bar-revenue",
                tooltip=rev_tip,
            )
        )

        # Profit bar (goes downward below zero baseline when negative)
        if pt.gross_profit >= ZERO:
            prof_y = value_to_y(pt.gross_profit)
            prof_h = max(0.0, round(zero_y - prof_y, 1))
            if pt.gross_profit > ZERO and prof_h < 2.0:
                prof_h = 2.0
                prof_y = round(zero_y - prof_h, 1)
            prof_class = "chart-bar-profit"
        else:
            prof_y = zero_y
            prof_bottom = value_to_y(pt.gross_profit)
            prof_h = max(2.0, round(prof_bottom - zero_y, 1))
            prof_class = "chart-bar-loss"

        margin_txt = f"{pt.margin_pct:.2f}%" if pt.margin_pct is not None else "N/A"
        prof_tip = (
            f"{pt.label} — Profit: {format_money(pt.gross_profit, currency_symbol)} "
            f"(Margin: {margin_txt})"
        )
        bars.append(
            ChartBar(
                x=prof_x,
                y=prof_y,
                width=bar_w,
                height=prof_h,
                css_class=prof_class,
                tooltip=prof_tip,
            )
        )

        x_labels.append(ChartLabel(x=round(center_x, 1), y=244.0, text=pt.label))

    return MonthlyChartData(
        width=svg_width,
        height=svg_height,
        plot_left=plot_left,
        plot_right=plot_right,
        zero_y=zero_y,
        gridlines=gridlines,
        bars=bars,
        x_labels=x_labels,
    )
