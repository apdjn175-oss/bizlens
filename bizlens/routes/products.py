"""Product management routes (list, add, edit, delete, CSV import/export)."""

from __future__ import annotations

import hmac
import json
import re
import secrets
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from flask import (
    Blueprint,
    Response,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from bizlens import get_db
from bizlens.calculations import (
    calculate_product_metrics,
    classify_stock_status,
    to_decimal,
)
from bizlens.config import (
    CSV_PREVIEW_TTL_SECONDS,
    MAX_CSV_ROWS,
    MAX_CSV_UPLOAD_BYTES,
)
from bizlens.csv_io import (
    PRODUCT_CSV_COLUMNS,
    REQUIRED_COLUMNS,
    export_products_csv,
    parse_and_validate_products_csv,
    sample_products_csv,
)
from bizlens.db import (
    DuplicateSKUError,
    ProductNotFoundError,
    StaleStockError,
    create_product,
    create_products_bulk,
    delete_product,
    get_default_low_stock_threshold,
    get_product,
    list_existing_skus,
    list_products,
    update_product,
)
from bizlens.validators import (
    ADJUSTMENT_REASONS,
    format_adjustment_note,
    validate_adjustment_reason,
    validate_integer,
    validate_note,
    validate_product_form,
)

bp = Blueprint("products", __name__, url_prefix="/products")

_PREVIEW_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
_SESSION_PREVIEW_KEY = "_csv_preview_token"


def _preview_dir() -> Path:
    base = Path(current_app.config["DATABASE_PATH"]).resolve().parent / "csv_previews"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _cleanup_expired_previews(directory: Path, ttl_seconds: int) -> None:
    cutoff = time.time() - ttl_seconds
    for path in directory.glob("*.json"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            continue


def _delete_preview(token: str | None) -> None:
    if not token or not _PREVIEW_TOKEN_RE.fullmatch(token):
        return
    directory = _preview_dir().resolve()
    target = (directory / f"{token}.json").resolve()
    if target.parent != directory:
        return
    target.unlink(missing_ok=True)


def _save_preview(rows: list[dict[str, Any]]) -> str:
    old_token = session.pop(_SESSION_PREVIEW_KEY, None)
    _delete_preview(old_token)

    directory = _preview_dir().resolve()
    ttl = int(current_app.config.get("CSV_PREVIEW_TTL_SECONDS", CSV_PREVIEW_TTL_SECONDS))
    _cleanup_expired_previews(directory, ttl)

    token = secrets.token_urlsafe(32)
    target = (directory / f"{token}.json").resolve()
    if target.parent != directory:
        raise ValueError("Invalid preview storage path.")

    payload = {"created_at": time.time(), "rows": rows}
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    session[_SESSION_PREVIEW_KEY] = token
    return token


def _consume_preview(form_token: str) -> list[dict[str, Any]] | None:
    session_token = session.get(_SESSION_PREVIEW_KEY)
    if (
        not session_token
        or not isinstance(session_token, str)
        or not form_token
        or not _PREVIEW_TOKEN_RE.fullmatch(form_token)
        or not hmac.compare_digest(session_token, form_token)
    ):
        return None

    session.pop(_SESSION_PREVIEW_KEY, None)
    directory = _preview_dir().resolve()
    target = (directory / f"{form_token}.json").resolve()
    if target.parent != directory or not target.is_file():
        return None

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        target.unlink(missing_ok=True)
        return None
    finally:
        target.unlink(missing_ok=True)

    ttl = int(current_app.config.get("CSV_PREVIEW_TTL_SECONDS", CSV_PREVIEW_TTL_SECONDS))
    created_at = float(raw.get("created_at", 0))
    if time.time() - created_at > ttl:
        return None

    rows = raw.get("rows")
    if not isinstance(rows, list) or not rows:
        return None
    return rows


def _csv_download_response(content: str, filename: str) -> Response:
    return Response(
        content.encode("utf-8"),
        status=200,
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@bp.route("/")
def list_view():
    search = request.args.get("q", "").strip()
    conn = get_db()
    rows = list_products(conn, search=search)
    default_threshold = get_default_low_stock_threshold(conn)

    products = []
    for row in rows:
        metrics = calculate_product_metrics(
            purchase_cost=to_decimal(row["purchase_cost"]),
            selling_price=to_decimal(row["selling_price"]),
            extra_cost_per_unit=to_decimal(row["extra_cost_per_unit"]),
            stock_quantity=int(row["stock_quantity"]),
        )
        raw_rl = row.get("reorder_level")
        custom_rl = None if raw_rl is None else int(raw_rl)
        stock_status, effective_threshold, threshold_source = classify_stock_status(
            int(row["stock_quantity"]), custom_rl, default_threshold
        )
        products.append(
            {
                **row,
                "metrics": metrics,
                "stock_status": stock_status,
                "effective_threshold": effective_threshold,
                "threshold_source": threshold_source,
            }
        )

    return render_template(
        "products.html",
        products=products,
        search=search,
        default_threshold=default_threshold,
    )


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
        "reorder_level": "",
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

    current_stock = int(product["stock_quantity"])
    expected_stock = current_stock
    errors: dict[str, str] = {}
    stale_error: str | None = None
    http_status = 200

    form_data = {
        "sku": str(product["sku"]),
        "name": str(product["name"]),
        "purchase_cost": str(product["purchase_cost"]),
        "selling_price": str(product["selling_price"]),
        "extra_cost_per_unit": str(product["extra_cost_per_unit"]),
        "stock_quantity": str(current_stock),
        "reorder_level": (
            "" if product.get("reorder_level") is None else str(product["reorder_level"])
        ),
        "adjustment_reason": "",
        "adjustment_note": "",
    }

    if request.method == "POST":
        form_data = {key: request.form.get(key, "").strip() for key in form_data}
        result = validate_product_form(request.form)
        adj_note, note_err = validate_note(request.form.get("adjustment_note"))
        if note_err:
            errors["adjustment_note"] = note_err

        raw_expected = request.form.get("expected_stock", "").strip()
        expected_val, exp_err = validate_integer(
            raw_expected, "Expected stock", min_value=0, max_value=1_000_000
        )
        if exp_err or expected_val is None:
            stale_error = (
                "Missing or invalid expected stock snapshot. "
                "Please reload the page and review the current stock before saving."
            )
            http_status = 409
        else:
            expected_stock = expected_val
            stock_changed = (
                "stock_quantity" in result.data
                and int(result.data["stock_quantity"]) != expected_stock
            )
            adj_reason, reason_err = validate_adjustment_reason(
                request.form.get("adjustment_reason"),
                required=stock_changed,
            )
            if reason_err:
                errors["adjustment_reason"] = reason_err

            if result.is_valid and not note_err and not reason_err:
                combined_note = format_adjustment_note(adj_reason, adj_note) if stock_changed else ""
                try:
                    update_product(
                        conn,
                        product_id,
                        **result.data,
                        adjustment_note=combined_note,
                        expected_stock=expected_stock,
                    )
                except DuplicateSKUError as exc:
                    errors["sku"] = str(exc)
                except StaleStockError as exc:
                    stale_error = str(exc)
                    http_status = 409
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
                errors = {**result.errors, **errors}

    return (
        render_template(
            "product_form.html",
            mode="edit",
            form_data=form_data,
            errors=errors,
            product_id=product_id,
            current_stock=current_stock,
            expected_stock=expected_stock,
            adjustment_reasons=ADJUSTMENT_REASONS,
            stale_error=stale_error,
        ),
        http_status,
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


@bp.route("/sample-csv")
def sample_csv_view():
    """Download a fictional sample product CSV template."""
    return _csv_download_response(sample_products_csv(), "bizlens-sample-products.csv")


@bp.route("/export")
def export_csv_view():
    """Export all catalog products as a spreadsheet-safe UTF-8 CSV."""
    conn = get_db()
    products = list_products(conn)
    return _csv_download_response(export_products_csv(products), "bizlens-products.csv")


@bp.route("/import", methods=["GET", "POST"])
def import_csv_view():
    """Upload a product CSV and preview valid rows, duplicates, and errors before saving."""
    max_bytes = int(current_app.config.get("MAX_CSV_UPLOAD_BYTES", MAX_CSV_UPLOAD_BYTES))
    max_rows = int(current_app.config.get("MAX_CSV_ROWS", MAX_CSV_ROWS))
    max_kb = max_bytes // 1024

    preview = None
    preview_token = ""
    upload_error: str | None = None

    if request.method == "POST":
        # Clear any previously staged preview whenever a new upload is attempted
        old_token = session.pop(_SESSION_PREVIEW_KEY, None)
        _delete_preview(old_token)

        uploaded = request.files.get("csv_file")
        if uploaded is None or not uploaded.filename or not uploaded.filename.strip():
            upload_error = "Please select a .csv file to upload."
        elif not uploaded.filename.strip().lower().endswith(".csv"):
            upload_error = "Only .csv files are accepted."
        else:
            raw_bytes = uploaded.stream.read(max_bytes + 1)
            conn = get_db()
            existing_skus = list_existing_skus(conn)
            preview = parse_and_validate_products_csv(
                raw_bytes,
                existing_skus,
                max_bytes=max_bytes,
                max_rows=max_rows,
            )
            if preview.can_import:
                preview_token = _save_preview(preview.valid_payload)

    return render_template(
        "products_import.html",
        preview=preview,
        preview_token=preview_token,
        upload_error=upload_error,
        columns=PRODUCT_CSV_COLUMNS,
        required_columns=REQUIRED_COLUMNS,
        max_kb=max_kb,
        max_rows=max_rows,
    )


@bp.route("/import/confirm", methods=["POST"])
def import_csv_confirm_view():
    """Commit a previously validated CSV preview atomically inside one transaction."""
    form_token = request.form.get("preview_token", "").strip()
    rows = _consume_preview(form_token)
    if rows is None:
        flash(
            "Import preview expired or is invalid. Please upload the CSV again.",
            "error",
        )
        return redirect(url_for("products.import_csv_view"))

    products_to_insert: list[dict[str, Any]] = []
    for row in rows:
        validation = validate_product_form(row)
        if not validation.is_valid:
            flash(
                "Import cancelled because one or more staged rows failed validation. "
                "No products were saved.",
                "error",
            )
            return redirect(url_for("products.import_csv_view"))
        products_to_insert.append(
            {
                "sku": validation.data["sku"],
                "name": validation.data["name"],
                "purchase_cost": Decimal(validation.data["purchase_cost"]),
                "selling_price": Decimal(validation.data["selling_price"]),
                "extra_cost_per_unit": Decimal(validation.data["extra_cost_per_unit"]),
                "stock_quantity": int(validation.data["stock_quantity"]),
                "reorder_level": validation.data["reorder_level"],
            }
        )

    conn = get_db()
    try:
        imported_count = create_products_bulk(conn, products_to_insert)
    except DuplicateSKUError as exc:
        flash(str(exc), "error")
        return redirect(url_for("products.import_csv_view"))

    flash(f"Successfully imported {imported_count} product(s) from CSV.", "success")
    return redirect(url_for("products.list_view"))


@bp.route("/import/cancel", methods=["POST"])
def import_csv_cancel_view():
    """Discard a staged CSV import preview without saving any records."""
    old_token = session.pop(_SESSION_PREVIEW_KEY, None)
    _delete_preview(old_token)
    flash("CSV import cancelled. No products were saved.", "info")
    return redirect(url_for("products.import_csv_view"))
