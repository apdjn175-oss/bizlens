"""Explainable business insights route."""

from __future__ import annotations

from flask import Blueprint, current_app, render_template, request

from bizlens import get_active_currency, get_db
from bizlens.calculations import analyze_dead_stock
from bizlens.db import (
    get_default_low_stock_threshold,
    list_products_with_last_sale,
    list_sales,
)
from bizlens.insights import build_insights
from bizlens.validators import validate_dead_stock_days

bp = Blueprint("insights", __name__, url_prefix="/insights")


@bp.route("/")
def index():
    default_days = int(current_app.config.get("DEFAULT_DEAD_STOCK_DAYS", 90))
    threshold_days, days_error = validate_dead_stock_days(
        request.args.get("days", ""), default=default_days
    )

    conn = get_db()
    products = list_products_with_last_sale(conn)
    sales = list_sales(conn)
    default_low_stock = get_default_low_stock_threshold(conn)
    dead_report = analyze_dead_stock(products, threshold_days=threshold_days)
    _, active_symbol = get_active_currency(conn)
    alerts = build_insights(
        products,
        sales,
        dead_report,
        currency_symbol=active_symbol,
        default_low_stock_threshold=default_low_stock,
    )

    severity_filter = request.args.get("severity", "all").strip().lower()
    if severity_filter in {"critical", "warning", "info"}:
        filtered_alerts = [a for a in alerts if a.severity == severity_filter]
    else:
        severity_filter = "all"
        filtered_alerts = alerts

    counts = {
        "all": len(alerts),
        "critical": sum(1 for a in alerts if a.severity == "critical"),
        "warning": sum(1 for a in alerts if a.severity == "warning"),
        "info": sum(1 for a in alerts if a.severity == "info"),
    }

    return render_template(
        "insights.html",
        alerts=filtered_alerts,
        counts=counts,
        severity_filter=severity_filter,
        threshold_days=threshold_days,
        days_error=days_error,
    )
