"""Inventory Valuation route showing stock value using manually maintained unit costs."""

from __future__ import annotations

from flask import Blueprint, render_template, request

from bizlens import get_db
from bizlens.calculations import calculate_inventory_valuation
from bizlens.db import list_products

bp = Blueprint("valuation", __name__, url_prefix="/inventory-valuation")

VALID_FILTERS = {"all", "valued", "missing_cost", "zero_cost", "in_stock"}


@bp.route("/")
def index():
    conn = get_db()
    products = list_products(conn)
    report = calculate_inventory_valuation(products)

    status_filter = request.args.get("status", "all").strip().lower()
    if status_filter not in VALID_FILTERS:
        status_filter = "all"

    search = request.args.get("q", "").strip()
    search_lower = search.lower()

    def matches_search(item) -> bool:
        if not search_lower:
            return True
        return search_lower in item.sku.lower() or search_lower in item.name.lower()

    valued_items = [i for i in report.valued_items if matches_search(i)]
    missing_items = [i for i in report.missing_cost_items if matches_search(i)]

    if status_filter == "valued":
        missing_items = []
    elif status_filter == "missing_cost":
        valued_items = []
    elif status_filter == "zero_cost":
        valued_items = [i for i in valued_items if i.cost_status == "zero_cost"]
        missing_items = []
    elif status_filter == "in_stock":
        valued_items = [i for i in valued_items if i.stock_quantity > 0]
        missing_items = [i for i in missing_items if i.stock_quantity > 0]

    return render_template(
        "inventory_valuation.html",
        report=report,
        valued_items=valued_items,
        missing_items=missing_items,
        status_filter=status_filter,
        search=search,
    )
