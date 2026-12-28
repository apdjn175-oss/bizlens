"""Dead stock analysis route with configurable inactivity threshold."""

from __future__ import annotations

from flask import Blueprint, current_app, render_template, request

from bizlens import get_db
from bizlens.calculations import analyze_dead_stock
from bizlens.db import list_products_with_last_sale
from bizlens.validators import validate_dead_stock_days

bp = Blueprint("dead_stock", __name__, url_prefix="/dead-stock")


@bp.route("/")
def index():
    default_days = int(current_app.config.get("DEFAULT_DEAD_STOCK_DAYS", 90))
    raw_days = request.args.get("days", "")
    threshold_days, days_error = validate_dead_stock_days(raw_days, default=default_days)

    conn = get_db()
    products = list_products_with_last_sale(conn)
    report = analyze_dead_stock(products, threshold_days=threshold_days)

    return render_template(
        "dead_stock.html",
        report=report,
        days_input=str(threshold_days),
        days_error=days_error,
    )
