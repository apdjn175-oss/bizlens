"""Sales recording and history routes."""

from __future__ import annotations

from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, url_for

from bizlens import get_db
from bizlens.calculations import calculate_sale_metrics, to_decimal
from bizlens.db import (
    InsufficientStockError,
    ProductNotFoundError,
    SaleNotFoundError,
    delete_sale,
    list_products,
    list_sales,
    record_sale,
)
from bizlens.validators import validate_sale_form

bp = Blueprint("sales", __name__, url_prefix="/sales")


def _sales_context(conn, form_data: dict[str, str], errors: dict[str, str]):
    products = list_products(conn)
    raw_sales = list_sales(conn)
    sales = []
    for sale in raw_sales:
        metrics = calculate_sale_metrics(
            quantity=int(sale["quantity"]),
            actual_selling_price=to_decimal(sale["actual_selling_price"]),
            unit_purchase_cost=to_decimal(sale["unit_purchase_cost"]),
            unit_extra_cost=to_decimal(sale["unit_extra_cost"]),
        )
        sales.append({**sale, "metrics": metrics})

    return render_template(
        "sales.html",
        products=products,
        sales=sales,
        form_data=form_data,
        errors=errors,
        today_iso=date.today().isoformat(),
    )


@bp.route("/", methods=["GET", "POST"])
def index():
    conn = get_db()
    errors: dict[str, str] = {}
    form_data = {
        "product_id": "",
        "quantity": "1",
        "actual_selling_price": "",
        "sale_date": date.today().isoformat(),
    }

    if request.method == "POST":
        form_data = {key: request.form.get(key, "").strip() for key in form_data}
        result = validate_sale_form(request.form)
        if result.is_valid:
            try:
                record_sale(
                    conn,
                    product_id=result.data["product_id"],
                    quantity=result.data["quantity"],
                    actual_selling_price=result.data["actual_selling_price"],
                    sale_date=result.data["sale_date"],
                )
            except ProductNotFoundError:
                errors["product_id"] = "Selected product does not exist."
            except InsufficientStockError as exc:
                errors["quantity"] = (
                    f"Only {exc.available} unit(s) of {exc.sku} are in stock "
                    f"(you entered {exc.requested})."
                )
            else:
                flash("Sale recorded and stock updated.", "success")
                return redirect(url_for("sales.index"))
        else:
            errors = result.errors

    return _sales_context(conn, form_data, errors)


@bp.route("/<int:sale_id>/delete", methods=["POST"])
def delete_view(sale_id: int):
    conn = get_db()
    try:
        deleted = delete_sale(conn, sale_id)
    except SaleNotFoundError:
        flash("Sale record not found.", "error")
    else:
        if deleted["product_id"] is not None:
            flash(
                f"Removed sale #{deleted['id']} ({deleted['product_sku']}) and restored "
                f"{deleted['quantity']} unit(s) to stock.",
                "success",
            )
        else:
            flash(
                f"Removed sale #{deleted['id']} ({deleted['product_sku']}). "
                "The original product no longer exists, so stock was not adjusted.",
                "success",
            )
    return redirect(url_for("sales.index"))
