"""Sales recording and history routes."""

from __future__ import annotations

from datetime import date, timedelta

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for

from bizlens import get_active_currency, get_db
from bizlens.calculations import (
    calculate_sale_metrics,
    calculate_sales_dashboard,
    to_decimal,
)
from bizlens.charts import build_monthly_chart
from bizlens.db import (
    InsufficientStockError,
    ProductNotFoundError,
    SaleNotFoundError,
    delete_sale,
    list_products,
    list_sales,
    record_sale,
)
from bizlens.validators import validate_date, validate_sale_form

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


@bp.route("/dashboard")
def dashboard_view():
    """Sales Dashboard with date filters, KPIs, top 5 products, and monthly trend chart."""
    today = date.today()
    raw_start = request.args.get("start", "").strip()
    raw_end = request.args.get("end", "").strip()

    filter_errors: list[str] = []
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

    conn = get_db()
    has_any_sales = bool(list_sales(conn, limit=1))

    if filter_errors:
        filtered_sales = []
    else:
        filtered_sales = list_sales(conn, start_date=start_date, end_date=end_date)

    metrics = calculate_sales_dashboard(filtered_sales, top_n=5)
    _, currency_symbol = get_active_currency(conn)
    chart = build_monthly_chart(metrics.monthly_trend, currency_symbol=currency_symbol)

    presets = {
        "last_30_start": (today - timedelta(days=29)).isoformat(),
        "last_90_start": (today - timedelta(days=89)).isoformat(),
        "year_start": date(today.year, 1, 1).isoformat(),
        "today": today.isoformat(),
    }

    has_active_filter = bool(raw_start or raw_end)

    return render_template(
        "sales_dashboard.html",
        metrics=metrics,
        chart=chart,
        start_input=raw_start,
        end_input=raw_end,
        filter_errors=filter_errors,
        has_active_filter=has_active_filter,
        has_any_sales=has_any_sales,
        presets=presets,
    )
