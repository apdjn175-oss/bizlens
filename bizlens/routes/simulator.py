"""Discount simulator route (server-side Decimal calculations)."""

from __future__ import annotations

from flask import Blueprint, render_template, request

from bizlens import get_db
from bizlens.calculations import simulate_discount
from bizlens.db import list_products
from bizlens.validators import validate_discount_form

bp = Blueprint("simulator", __name__, url_prefix="/simulator")


@bp.route("/", methods=["GET", "POST"])
def index():
    conn = get_db()
    products = list_products(conn)
    errors: dict[str, str] = {}
    result = None

    form_data = {
        "product_id": "",
        "purchase_cost": "",
        "extra_cost_per_unit": "0.00",
        "selling_price": "",
        "discount_type": "percent",
        "discount_value": "15",
        "quantity": "1",
    }

    if request.method == "POST":
        form_data = {key: request.form.get(key, "").strip() for key in form_data}
        if not form_data["discount_type"]:
            form_data["discount_type"] = "percent"
        validation = validate_discount_form(request.form)
        if validation.is_valid:
            try:
                result = simulate_discount(**validation.data)
            except ValueError as exc:
                errors["discount_value"] = str(exc)
        else:
            errors = validation.errors

    return render_template(
        "simulator.html",
        products=products,
        form_data=form_data,
        errors=errors,
        result=result,
    )
