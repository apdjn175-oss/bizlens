"""Product management routes (list, add, edit, delete)."""

from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from bizlens import get_db
from bizlens.calculations import calculate_product_metrics, to_decimal
from bizlens.db import (
    DuplicateSKUError,
    ProductNotFoundError,
    create_product,
    delete_product,
    get_product,
    list_products,
    update_product,
)
from bizlens.validators import validate_product_form

bp = Blueprint("products", __name__, url_prefix="/products")


@bp.route("/")
def list_view():
    search = request.args.get("q", "").strip()
    conn = get_db()
    rows = list_products(conn, search=search)

    products = []
    for row in rows:
        metrics = calculate_product_metrics(
            purchase_cost=to_decimal(row["purchase_cost"]),
            selling_price=to_decimal(row["selling_price"]),
            extra_cost_per_unit=to_decimal(row["extra_cost_per_unit"]),
            stock_quantity=int(row["stock_quantity"]),
        )
        products.append({**row, "metrics": metrics})

    return render_template("products.html", products=products, search=search)


@bp.route("/new", methods=["GET", "POST"])
def create_view():
    errors: dict[str, str] = {}
    form_data: dict[str, str] = {
        "sku": "",
        "name": "",
        "purchase_cost": "",
        "selling_price": "",
        "extra_cost_per_unit": "0.00",
        "stock_quantity": "0",
    }

    if request.method == "POST":
        form_data = {key: request.form.get(key, "").strip() for key in form_data}
        result = validate_product_form(request.form)
        if result.is_valid:
            conn = get_db()
            try:
                create_product(conn, **result.data)
            except DuplicateSKUError as exc:
                errors["sku"] = str(exc)
            else:
                flash(f"Added product {result.data['name']} ({result.data['sku']}).", "success")
                return redirect(url_for("products.list_view"))
        else:
            errors = result.errors

    return render_template(
        "product_form.html",
        mode="create",
        form_data=form_data,
        errors=errors,
        product_id=None,
    )


@bp.route("/<int:product_id>/edit", methods=["GET", "POST"])
def edit_view(product_id: int):
    conn = get_db()
    product = get_product(conn, product_id)
    if product is None:
        flash("Product not found.", "error")
        return redirect(url_for("products.list_view"))

    errors: dict[str, str] = {}
    form_data = {
        "sku": str(product["sku"]),
        "name": str(product["name"]),
        "purchase_cost": str(product["purchase_cost"]),
        "selling_price": str(product["selling_price"]),
        "extra_cost_per_unit": str(product["extra_cost_per_unit"]),
        "stock_quantity": str(product["stock_quantity"]),
    }

    if request.method == "POST":
        form_data = {key: request.form.get(key, "").strip() for key in form_data}
        result = validate_product_form(request.form)
        if result.is_valid:
            try:
                update_product(conn, product_id, **result.data)
            except DuplicateSKUError as exc:
                errors["sku"] = str(exc)
            except ProductNotFoundError:
                flash("Product no longer exists.", "error")
                return redirect(url_for("products.list_view"))
            else:
                flash(
                    f"Updated {result.data['name']} ({result.data['sku']}). "
                    "Historical sales keep their original cost snapshot.",
                    "success",
                )
                return redirect(url_for("products.list_view"))
        else:
            errors = result.errors

    return render_template(
        "product_form.html",
        mode="edit",
        form_data=form_data,
        errors=errors,
        product_id=product_id,
    )


@bp.route("/<int:product_id>/delete", methods=["POST"])
def delete_view(product_id: int):
    conn = get_db()
    try:
        deleted = delete_product(conn, product_id)
    except ProductNotFoundError:
        flash("Product not found.", "error")
    else:
        flash(
            f"Deleted {deleted['name']} ({deleted['sku']}). "
            "Any past sales records were preserved with their cost snapshots.",
            "success",
        )
    return redirect(url_for("products.list_view"))
