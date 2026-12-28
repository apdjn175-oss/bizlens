"""Inventory movement history route with filters and pagination."""

from __future__ import annotations

import math
from datetime import date

from flask import Blueprint, current_app, render_template, request

from bizlens import get_db
from bizlens.config import MOVEMENTS_PER_PAGE
from bizlens.db import list_inventory_movements, list_products
from bizlens.validators import validate_date, validate_integer

bp = Blueprint("movements", __name__, url_prefix="/inventory-movements")

REASON_LABELS = {
    "sale": "Sale",
    "sale_deleted": "Sale Deleted",
    "manual_adjustment": "Manual Adjustment",
    "initial_stock": "Initial Stock",
    "csv_import": "CSV Import",
    "purchase_received": "Purchase Received",
    "purchase_reversed": "Purchase Reversed",
}
VALID_REASONS = set(REASON_LABELS.keys())


@bp.route("/")
def index():
    today = date.today()
    conn = get_db()
    products = list_products(conn)

    filter_errors: list[str] = []

    raw_product_id = request.args.get("product_id", "").strip()
    product_id: int | None = None
    if raw_product_id:
        pid, err = validate_integer(raw_product_id, "Product", min_value=1, max_value=1_000_000_000)
        if err:
            filter_errors.append(err)
        else:
            product_id = pid

    raw_reason = request.args.get("reason", "all").strip().lower()
    reason_filter: str | None = None
    if raw_reason and raw_reason != "all":
        if raw_reason in VALID_REASONS:
            reason_filter = raw_reason
        else:
            raw_reason = "all"

    raw_start = request.args.get("start", "").strip()
    raw_end = request.args.get("end", "").strip()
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

    search = request.args.get("q", "").strip()
    per_page = int(current_app.config.get("MOVEMENTS_PER_PAGE", MOVEMENTS_PER_PAGE))

    raw_page = request.args.get("page", "1").strip()
    page_val, page_err = validate_integer(raw_page, "Page", min_value=1, max_value=1_000_000)
    page = 1 if page_err or page_val is None else page_val

    # Check whether any movement exists in the DB at all (for distinct empty state)
    _, overall_total, _ = list_inventory_movements(conn, page=1, per_page=1)
    has_any_movements = overall_total > 0

    if filter_errors:
        movements = []
        total_count = 0
        summary = {"total_movements": 0, "units_in": 0, "units_out": 0, "net_change": 0}
        total_pages = 1
        page = 1
    else:
        movements, total_count, summary = list_inventory_movements(
            conn,
            product_id=product_id,
            reason=reason_filter,
            start_date=start_date,
            end_date=end_date,
            search=search,
            page=page,
            per_page=per_page,
        )
        total_pages = max(1, math.ceil(total_count / per_page)) if total_count > 0 else 1
        if page > total_pages:
            page = total_pages
            movements, total_count, summary = list_inventory_movements(
                conn,
                product_id=product_id,
                reason=reason_filter,
                start_date=start_date,
                end_date=end_date,
                search=search,
                page=page,
                per_page=per_page,
            )

    has_active_filter = bool(
        raw_product_id or (raw_reason and raw_reason != "all") or raw_start or raw_end or search
    )

    return render_template(
        "inventory_movements.html",
        movements=movements,
        products=products,
        summary=summary,
        reason_labels=REASON_LABELS,
        product_id_input=raw_product_id,
        reason_input=raw_reason or "all",
        start_input=raw_start,
        end_input=raw_end,
        search=search,
        filter_errors=filter_errors,
        has_active_filter=has_active_filter,
        has_any_movements=has_any_movements,
        page=page,
        per_page=per_page,
        total_count=total_count,
        total_pages=total_pages,
    )
