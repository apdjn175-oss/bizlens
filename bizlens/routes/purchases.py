"""Purchase order, receiving, reversal, and history routes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from flask import Blueprint, flash, redirect, render_template, request, url_for

from bizlens import get_db
from bizlens.calculations import ZERO, round_money
from bizlens.db import (
    InsufficientStockError,
    InvalidPurchaseStateError,
    ProductNotFoundError,
    PurchaseNotFoundError,
    SupplierNotFoundError,
    create_purchase,
    delete_purchase,
    find_duplicate_purchases,
    get_product,
    get_purchase,
    list_products,
    list_purchases,
    list_suppliers,
    receive_purchase,
    reverse_purchase,
    update_purchase,
)
from bizlens.validators import validate_date, validate_integer, validate_purchase_form

bp = Blueprint("purchases", __name__, url_prefix="/purchases")


def _compute_purchase_summary(purchases: list[dict]) -> dict:
    ordered_count = 0
    received_count = 0
    reversed_count = 0
    received_spend = ZERO
    ordered_spend = ZERO

    for p in purchases:
        amount = Decimal(str(p["total_cost"]))
        if p["status"] == "ordered":
            ordered_count += 1
            ordered_spend += amount
        elif p["status"] == "received":
            received_count += 1
            received_spend += amount
        elif p["status"] == "reversed":
            reversed_count += 1

    return {
        "total_count": len(purchases),
        "ordered_count": ordered_count,
        "received_count": received_count,
        "reversed_count": reversed_count,
        "received_spend": round_money(received_spend),
        "ordered_spend": round_money(ordered_spend),
    }


def _parse_history_filters(args, today: date):
    filter_errors: list[str] = []

    raw_supplier = args.get("filter_supplier", "").strip()
    supplier_filter: int | None = None
    if raw_supplier:
        val, err = validate_integer(raw_supplier, "Supplier filter", min_value=1, max_value=1_000_000_000)
        if err:
            filter_errors.append(err)
        else:
            supplier_filter = val

    raw_product = args.get("filter_product", "").strip()
    product_filter: int | None = None
    if raw_product:
        val, err = validate_integer(raw_product, "Product filter", min_value=1, max_value=1_000_000_000)
        if err:
            filter_errors.append(err)
        else:
            product_filter = val

    raw_status = args.get("status", "all").strip().lower()
    status_filter = raw_status if raw_status in {"ordered", "received", "reversed"} else None

    raw_start = args.get("start", "").strip()
    raw_end = args.get("end", "").strip()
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

    search = args.get("q", "").strip()

    return {
        "supplier_filter": supplier_filter,
        "product_filter": product_filter,
        "status_filter": status_filter,
        "start_date": start_date,
        "end_date": end_date,
        "search": search,
        "raw_supplier": raw_supplier,
        "raw_product": raw_product,
        "raw_status": raw_status if status_filter else "all",
        "raw_start": raw_start,
        "raw_end": raw_end,
        "filter_errors": filter_errors,
        "has_active_filter": bool(
            raw_supplier or raw_product or status_filter or raw_start or raw_end or search
        ),
    }


@bp.route("/", methods=["GET", "POST"])
def index():
    today = date.today()
    conn = get_db()
    suppliers = list_suppliers(conn)
    products = list_products(conn)

    errors: dict[str, str] = {}
    duplicates: list[dict] = []
    receive_now = False
    confirm_duplicate = False

    form_data = {
        "supplier_id": "",
        "product_id": "",
        "quantity": "1",
        "unit_cost": "",
        "extra_cost_per_unit": "0.00",
        "reference_number": "",
        "purchase_date": today.isoformat(),
        "note": "",
    }

    # Preselect product from Stock Alerts "Order" shortcut (?product_id=<id>)
    if request.method == "GET":
        pre_pid = request.args.get("product_id", "").strip()
        if pre_pid:
            pid_val, pid_err = validate_integer(pre_pid, "Product", min_value=1, max_value=1_000_000_000)
            if not pid_err and pid_val is not None:
                pre_prod = get_product(conn, pid_val)
                if pre_prod is not None:
                    form_data["product_id"] = str(pre_prod["id"])
                    form_data["unit_cost"] = str(pre_prod["purchase_cost"])
                    form_data["extra_cost_per_unit"] = str(pre_prod["extra_cost_per_unit"])

    if request.method == "POST":
        form_data = {key: request.form.get(key, "").strip() for key in form_data}
        receive_now = request.form.get("receive_now") == "1"
        confirm_duplicate = request.form.get("confirm_duplicate") == "1"

        result = validate_purchase_form(request.form, today=today)
        if result.is_valid:
            matches = find_duplicate_purchases(
                conn,
                supplier_id=result.data["supplier_id"],
                product_id=result.data["product_id"],
                reference_number=result.data["reference_number"],
                purchase_date=result.data["purchase_date"],
            )
            if matches and not confirm_duplicate:
                duplicates = matches
            else:
                try:
                    purchase_id = create_purchase(
                        conn,
                        **result.data,
                        receive_now=receive_now,
                    )
                except SupplierNotFoundError:
                    errors["supplier_id"] = "Selected supplier does not exist."
                except ProductNotFoundError:
                    errors["product_id"] = "Selected product does not exist."
                else:
                    if receive_now:
                        flash(
                            f"Recorded and received Purchase #{purchase_id}. "
                            "Stock updated and movement logged (product unit cost left unchanged).",
                            "success",
                        )
                    else:
                        flash(
                            f"Saved Purchase #{purchase_id} as Ordered. "
                            "Stock will be added when you mark it received.",
                            "success",
                        )
                    return redirect(url_for("purchases.index"))
        else:
            errors = result.errors

    filters = _parse_history_filters(request.args, today)
    if filters["filter_errors"]:
        purchases: list[dict] = []
    else:
        purchases = list_purchases(
            conn,
            supplier_id=filters["supplier_filter"],
            product_id=filters["product_filter"],
            status=filters["status_filter"],
            start_date=filters["start_date"],
            end_date=filters["end_date"],
            search=filters["search"],
        )

    summary = _compute_purchase_summary(purchases)

    return render_template(
        "purchases.html",
        suppliers=suppliers,
        products=products,
        purchases=purchases,
        summary=summary,
        form_data=form_data,
        errors=errors,
        duplicates=duplicates,
        receive_now=receive_now,
        confirm_duplicate=confirm_duplicate,
        filters=filters,
        today_iso=today.isoformat(),
    )


@bp.route("/<int:purchase_id>/edit", methods=["GET", "POST"])
def edit_view(purchase_id: int):
    today = date.today()
    conn = get_db()
    purchase = get_purchase(conn, purchase_id)
    if purchase is None:
        flash("Purchase not found.", "error")
        return redirect(url_for("purchases.index"))
    if purchase["status"] != "ordered":
        flash(
            f"Purchase #{purchase_id} is '{purchase['status']}' and cannot be edited.",
            "error",
        )
        return redirect(url_for("purchases.index"))

    suppliers = list_suppliers(conn)
    products = list_products(conn)
    errors: dict[str, str] = {}
    duplicates: list[dict] = []
    confirm_duplicate = False

    form_data = {
        "supplier_id": "" if purchase["supplier_id"] is None else str(purchase["supplier_id"]),
        "product_id": "" if purchase["product_id"] is None else str(purchase["product_id"]),
        "quantity": str(purchase["quantity"]),
        "unit_cost": str(purchase["unit_cost"]),
        "extra_cost_per_unit": str(purchase["extra_cost_per_unit"]),
        "reference_number": str(purchase["reference_number"]),
        "purchase_date": str(purchase["purchase_date"]),
        "note": str(purchase["note"]),
    }

    if request.method == "POST":
        form_data = {key: request.form.get(key, "").strip() for key in form_data}
        confirm_duplicate = request.form.get("confirm_duplicate") == "1"
        result = validate_purchase_form(request.form, today=today)
        if result.is_valid:
            matches = find_duplicate_purchases(
                conn,
                supplier_id=result.data["supplier_id"],
                product_id=result.data["product_id"],
                reference_number=result.data["reference_number"],
                purchase_date=result.data["purchase_date"],
                exclude_id=purchase_id,
            )
            if matches and not confirm_duplicate:
                duplicates = matches
            else:
                try:
                    update_purchase(conn, purchase_id, **result.data)
                except SupplierNotFoundError:
                    errors["supplier_id"] = "Selected supplier does not exist."
                except ProductNotFoundError:
                    errors["product_id"] = "Selected product does not exist."
                except (PurchaseNotFoundError, InvalidPurchaseStateError) as exc:
                    flash(str(exc), "error")
                    return redirect(url_for("purchases.index"))
                else:
                    flash(f"Updated Purchase #{purchase_id}.", "success")
                    return redirect(url_for("purchases.index"))
        else:
            errors = result.errors

    return render_template(
        "purchase_edit.html",
        purchase=purchase,
        suppliers=suppliers,
        products=products,
        form_data=form_data,
        errors=errors,
        duplicates=duplicates,
        confirm_duplicate=confirm_duplicate,
        today_iso=today.isoformat(),
    )


@bp.route("/<int:purchase_id>/receive", methods=["POST"])
def receive_view(purchase_id: int):
    conn = get_db()
    try:
        received = receive_purchase(conn, purchase_id)
    except PurchaseNotFoundError:
        flash("Purchase not found.", "error")
    except InvalidPurchaseStateError as exc:
        flash(str(exc), "info")
    except ProductNotFoundError as exc:
        flash(str(exc), "error")
    else:
        flash(
            f"Received Purchase #{received['id']}: added {received['quantity']} unit(s) "
            f"of {received['product_sku']} to stock (product unit cost left unchanged).",
            "success",
        )
    return redirect(url_for("purchases.index"))


@bp.route("/<int:purchase_id>/reverse", methods=["POST"])
def reverse_view(purchase_id: int):
    conn = get_db()
    try:
        reversed_p = reverse_purchase(conn, purchase_id)
    except PurchaseNotFoundError:
        flash("Purchase not found.", "error")
    except InvalidPurchaseStateError as exc:
        flash(str(exc), "error")
    except ProductNotFoundError as exc:
        flash(str(exc), "error")
    except InsufficientStockError as exc:
        flash(
            f"Cannot reverse Purchase #{purchase_id}: only {exc.available} unit(s) of "
            f"{exc.sku} remain in stock ({exc.requested} needed). "
            "Use a manual stock adjustment if some units were already sold.",
            "error",
        )
    else:
        flash(
            f"Reversed Purchase #{reversed_p['id']} and removed {reversed_p['quantity']} unit(s) "
            f"of {reversed_p['product_sku']} from stock. History was preserved.",
            "success",
        )
    return redirect(url_for("purchases.index"))


@bp.route("/<int:purchase_id>/delete", methods=["POST"])
def delete_view(purchase_id: int):
    conn = get_db()
    try:
        deleted = delete_purchase(conn, purchase_id)
    except PurchaseNotFoundError:
        flash("Purchase not found.", "error")
    except InvalidPurchaseStateError as exc:
        flash(str(exc), "error")
    else:
        flash(
            f"Deleted ordered Purchase #{deleted['id']} ({deleted['product_sku']}). "
            "No stock had been received, so inventory was unchanged.",
            "success",
        )
    return redirect(url_for("purchases.index"))
