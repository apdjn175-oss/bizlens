"""Dashboard route showing KPIs, recent sales, and top alerts."""

from __future__ import annotations

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for

from bizlens import get_active_currency, get_db
from bizlens.calculations import (
    analyze_dead_stock,
    calculate_dashboard_summary,
    calculate_sale_metrics,
    calculate_stock_alerts,
    to_decimal,
)
from bizlens.config import SUPPORTED_CURRENCIES
from bizlens.db import (
    get_default_low_stock_threshold,
    list_products_with_last_sale,
    list_sales,
    set_currency_code,
)
from bizlens.insights import build_insights

bp = Blueprint("dashboard", __name__)


def _safe_local_redirect(raw_next: str | None) -> str:
    """Allow only single-slash relative local paths (blocks // and /\\ redirects)."""
    if not raw_next:
        return url_for("dashboard.index")
    candidate = raw_next.strip()
    if (
        not candidate.startswith("/")
        or candidate.startswith("//")
        or candidate.startswith("/\\")
        or "\\" in candidate
        or "\r" in candidate
        or "\n" in candidate
    ):
        return url_for("dashboard.index")
    return candidate


@bp.route("/")
def index():
    conn = get_db()
    products = list_products_with_last_sale(conn)
    sales = list_sales(conn)
    threshold_days = int(current_app.config.get("DEFAULT_DEAD_STOCK_DAYS", 90))
    default_low_stock = get_default_low_stock_threshold(conn)

    summary = calculate_dashboard_summary(products, sales)
    dead_report = analyze_dead_stock(products, threshold_days=threshold_days)
    dead_ids = {i.product_id for i in dead_report.no_sales_items} | {
        i.product_id for i in dead_report.stale_items
    }
    stock_report = calculate_stock_alerts(
        products,
        default_threshold=default_low_stock,
        dead_stock_ids=dead_ids,
    )
    _, active_symbol = get_active_currency(conn)
    alerts = build_insights(
        products,
        sales,
        dead_report,
        currency_symbol=active_symbol,
        stock_alert_report=stock_report,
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
        stock_report=stock_report,
        alerts=alerts[:4],
        total_alerts=len(alerts),
        recent_sales=recent_sales,
    )


@bp.route("/settings/currency", methods=["POST"])
def set_currency():
    conn = get_db()
    code = request.form.get("currency_code", "").strip().upper()
    target = _safe_local_redirect(request.form.get("next"))

    if code not in SUPPORTED_CURRENCIES:
        flash("Unsupported currency selected. Display currency was not changed.", "error")
        return redirect(target)

    set_currency_code(conn, code)
    label = SUPPORTED_CURRENCIES[code]["option_label"]
    flash(f"Display currency updated to {label}. Stored amounts were not converted.", "success")
    return redirect(target)
