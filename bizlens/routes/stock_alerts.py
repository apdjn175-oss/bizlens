"""Low-stock and out-of-stock alerts routes with configurable default threshold."""

from __future__ import annotations

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for

from bizlens import get_db
from bizlens.calculations import analyze_dead_stock, calculate_stock_alerts
from bizlens.db import (
    get_default_low_stock_threshold,
    list_products_with_last_sale,
    set_default_low_stock_threshold,
)
from bizlens.validators import validate_reorder_threshold

bp = Blueprint("stock_alerts", __name__, url_prefix="/stock-alerts")

VALID_STATUS_FILTERS = {"alerts", "out_of_stock", "low_stock", "healthy", "all"}
VALID_ACTIVITY_FILTERS = {"all", "active_only", "dead_only"}


@bp.route("/")
def index():
    conn = get_db()
    products = list_products_with_last_sale(conn)
    default_threshold = get_default_low_stock_threshold(conn)
    dead_days = int(current_app.config.get("DEFAULT_DEAD_STOCK_DAYS", 90))

    dead_report = analyze_dead_stock(products, threshold_days=dead_days)
    dead_ids = {i.product_id for i in dead_report.no_sales_items} | {
        i.product_id for i in dead_report.stale_items
    }
    report = calculate_stock_alerts(
        products,
        default_threshold=default_threshold,
        dead_stock_ids=dead_ids,
    )

    status_filter = request.args.get("status", "alerts").strip().lower()
    if status_filter not in VALID_STATUS_FILTERS:
        status_filter = "alerts"

    activity_filter = request.args.get("activity", "all").strip().lower()
    if activity_filter not in VALID_ACTIVITY_FILTERS:
        activity_filter = "all"

    search = request.args.get("q", "").strip()
    search_lower = search.lower()

    filtered = []
    for item in report.items:
        if status_filter == "alerts" and item.status not in {"out_of_stock", "low_stock"}:
            continue
        if status_filter in {"out_of_stock", "low_stock", "healthy"} and item.status != status_filter:
            continue

        if activity_filter == "active_only" and item.is_dead_stock:
            continue
        if activity_filter == "dead_only" and not item.is_dead_stock:
            continue

        if search_lower and search_lower not in item.sku.lower() and search_lower not in item.name.lower():
            continue

        filtered.append(item)

    return render_template(
        "stock_alerts.html",
        report=report,
        items=filtered,
        status_filter=status_filter,
        activity_filter=activity_filter,
        search=search,
        total_products=len(products),
    )


@bp.route("/settings", methods=["POST"])
def update_threshold_view():
    conn = get_db()
    current_default = get_default_low_stock_threshold(conn)
    value, err = validate_reorder_threshold(
        request.form.get("default_threshold"),
        default=current_default,
    )
    if err:
        flash(err, "error")
    else:
        set_default_low_stock_threshold(conn, value)
        if value == 0:
            flash(
                "Global default threshold set to 0 (low-stock alerts disabled by default; "
                "out-of-stock alerts remain active).",
                "success",
            )
        else:
            flash(f"Global default low-stock alert threshold updated to {value} unit(s).", "success")

    return redirect(url_for("stock_alerts.index"))
