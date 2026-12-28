"""Profit & Margin Analytics route strictly using sale-time cost snapshots."""

from __future__ import annotations

from datetime import date, timedelta

from flask import Blueprint, render_template, request

from bizlens import get_db
from bizlens.calculations import calculate_profit_margin_analytics
from bizlens.db import list_sales
from bizlens.validators import validate_date

bp = Blueprint("profit_analytics", __name__, url_prefix="/profit-analytics")

VALID_VIEWS = {"all", "loss", "unknown_cost", "zero_revenue"}


@bp.route("/")
def index():
    today = date.today()
    raw_start = request.args.get("start", "").strip()
    raw_end = request.args.get("end", "").strip()
    view_filter = request.args.get("view", "all").strip().lower()
    if view_filter not in VALID_VIEWS:
        view_filter = "all"
    search = request.args.get("q", "").strip()
    search_lower = search.lower()

    filter_errors: list[str] = []
    start_date: date | None = None
    end_date: date | None = None

    if raw_start:
        start_date, err = validate_date(raw_start, "Start date", allow_future=True, today=today)
        if err:
            filter_errors.append(err)
    if raw_end:
        end_date, err = validate_date(raw_end, "End date", allow_future=True, today=today)
        if err:
            filter_errors.append(err)
    if not filter_errors and start_date and end_date and start_date > end_date:
        filter_errors.append("Start date cannot be after end date.")

    conn = get_db()
    has_any_sales = bool(list_sales(conn, limit=1))

    if filter_errors:
        sales = []
    else:
        sales = list_sales(conn, start_date=start_date, end_date=end_date)

    report = calculate_profit_margin_analytics(sales)

    def matches_search(sku: str, name: str) -> bool:
        if not search_lower:
            return True
        return search_lower in sku.lower() or search_lower in name.lower()

    breakdown = [p for p in report.product_breakdown if matches_search(p.sku, p.name)]
    unknown_sales = [s for s in report.unknown_cost_sales if matches_search(s.sku, s.name)]

    if view_filter == "loss":
        breakdown = [p for p in breakdown if p.loss_orders > 0]
        unknown_sales = []
    elif view_filter == "unknown_cost":
        breakdown = [p for p in breakdown if p.unknown_cost_orders > 0]
    elif view_filter == "zero_revenue":
        breakdown = [p for p in breakdown if p.zero_revenue_orders > 0]
        unknown_sales = [s for s in unknown_sales if s.revenue == 0]

    presets = {
        "last_30_start": (today - timedelta(days=29)).isoformat(),
        "last_90_start": (today - timedelta(days=89)).isoformat(),
        "year_start": date(today.year, 1, 1).isoformat(),
        "today": today.isoformat(),
    }
    has_active_filter = bool(raw_start or raw_end)

    return render_template(
        "profit_analytics.html",
        report=report,
        breakdown=breakdown,
        unknown_sales=unknown_sales,
        start_input=raw_start,
        end_input=raw_end,
        view_filter=view_filter,
        search=search,
        filter_errors=filter_errors,
        has_active_filter=has_active_filter,
        has_any_sales=has_any_sales,
        presets=presets,
    )
