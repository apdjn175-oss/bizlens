"""Dashboard route showing KPIs, recent sales, and top alerts."""

from __future__ import annotations

from flask import Blueprint, current_app, render_template

from bizlens import get_db
from bizlens.calculations import (
    analyze_dead_stock,
    calculate_dashboard_summary,
    calculate_sale_metrics,
    to_decimal,
)
from bizlens.db import list_products_with_last_sale, list_sales
from bizlens.insights import build_insights

bp = Blueprint("dashboard", __name__)


@bp.route("/")
def index():
    conn = get_db()
    products = list_products_with_last_sale(conn)
    sales = list_sales(conn)
    threshold_days = int(current_app.config.get("DEFAULT_DEAD_STOCK_DAYS", 90))

    summary = calculate_dashboard_summary(products, sales)
    dead_report = analyze_dead_stock(products, threshold_days=threshold_days)
    alerts = build_insights(
        products,
        sales,
        dead_report,
        currency_symbol=current_app.config.get("CURRENCY_SYMBOL", "$"),
    )

    recent_sales = []
    for sale in sales[:6]:
        metrics = calculate_sale_metrics(
            quantity=int(sale["quantity"]),
            actual_selling_price=to_decimal(sale["actual_selling_price"]),
            unit_purchase_cost=to_decimal(sale["unit_purchase_cost"]),
            unit_extra_cost=to_decimal(sale["unit_extra_cost"]),
        )
        recent_sales.append({**sale, "metrics": metrics})

    return render_template(
        "dashboard.html",
        summary=summary,
        dead_report=dead_report,
        alerts=alerts[:4],
        total_alerts=len(alerts),
        recent_sales=recent_sales,
    )
