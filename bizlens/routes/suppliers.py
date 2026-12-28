"""Supplier management routes (list, add, edit, delete)."""

from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from bizlens import get_db
from bizlens.db import (
    DuplicateSupplierError,
    SupplierNotFoundError,
    create_supplier,
    delete_supplier,
    get_supplier,
    list_suppliers,
    update_supplier,
)
from bizlens.validators import validate_supplier_form

bp = Blueprint("suppliers", __name__, url_prefix="/suppliers")


@bp.route("/")
def list_view():
    search = request.args.get("q", "").strip()
    conn = get_db()
    suppliers = list_suppliers(conn, search=search)
    return render_template("suppliers.html", suppliers=suppliers, search=search)


@bp.route("/new", methods=["GET", "POST"])
def create_view():
    errors: dict[str, str] = {}
    form_data = {
        "name": "",
        "contact_name": "",
        "email": "",
        "phone": "",
        "notes": "",
    }

    if request.method == "POST":
        form_data = {key: request.form.get(key, "").strip() for key in form_data}
        result = validate_supplier_form(request.form)
        if result.is_valid:
            conn = get_db()
            try:
                create_supplier(conn, **result.data)
            except DuplicateSupplierError as exc:
                errors["name"] = str(exc)
            else:
                flash(f"Added supplier {result.data['name']}.", "success")
                return redirect(url_for("suppliers.list_view"))
        else:
            errors = result.errors

    return render_template(
        "supplier_form.html",
        mode="create",
        form_data=form_data,
        errors=errors,
        supplier_id=None,
    )


@bp.route("/<int:supplier_id>/edit", methods=["GET", "POST"])
def edit_view(supplier_id: int):
    conn = get_db()
    supplier = get_supplier(conn, supplier_id)
    if supplier is None:
        flash("Supplier not found.", "error")
        return redirect(url_for("suppliers.list_view"))

    errors: dict[str, str] = {}
    form_data = {
        "name": str(supplier["name"]),
        "contact_name": str(supplier["contact_name"]),
        "email": str(supplier["email"]),
        "phone": str(supplier["phone"]),
        "notes": str(supplier["notes"]),
    }

    if request.method == "POST":
        form_data = {key: request.form.get(key, "").strip() for key in form_data}
        result = validate_supplier_form(request.form)
        if result.is_valid:
            try:
                update_supplier(conn, supplier_id, **result.data)
            except DuplicateSupplierError as exc:
                errors["name"] = str(exc)
            except SupplierNotFoundError:
                flash("Supplier no longer exists.", "error")
                return redirect(url_for("suppliers.list_view"))
            else:
                flash(f"Updated supplier {result.data['name']}.", "success")
                return redirect(url_for("suppliers.list_view"))
        else:
            errors = result.errors

    return render_template(
        "supplier_form.html",
        mode="edit",
        form_data=form_data,
        errors=errors,
        supplier_id=supplier_id,
    )


@bp.route("/<int:supplier_id>/delete", methods=["POST"])
def delete_view(supplier_id: int):
    conn = get_db()
    try:
        deleted = delete_supplier(conn, supplier_id)
    except SupplierNotFoundError:
        flash("Supplier not found.", "error")
    else:
        flash(
            f"Deleted supplier {deleted['name']}. "
            "Historical purchase records keep their supplier name snapshot.",
            "success",
        )
    return redirect(url_for("suppliers.list_view"))
