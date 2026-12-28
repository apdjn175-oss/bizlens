"""Strict server-side input validators for BizLens forms."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from bizlens.calculations import HUNDRED, ZERO, round_money, round_pct
from bizlens.config import (
    MAX_CONTACT_LENGTH,
    MAX_DEAD_STOCK_DAYS,
    MAX_MONEY_VALUE,
    MAX_NOTE_LENGTH,
    MAX_QUANTITY,
    MAX_REF_LENGTH,
    MAX_SKU_LENGTH,
    MAX_TEXT_LENGTH,
    MIN_DEAD_STOCK_DAYS,
)

SKU_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MAX_MONEY = Decimal(MAX_MONEY_VALUE)


@dataclass(frozen=True)
class ValidationResult:
    """Result container returning cleaned data and field-level error messages."""

    data: dict[str, Any]
    errors: dict[str, str]

    @property
    def is_valid(self) -> bool:
        return not self.errors


def _clean_text(raw: Any) -> str:
    if raw is None:
        return ""
    return str(raw).strip()


def validate_money(
    raw: Any,
    field_label: str,
    *,
    allow_zero: bool = True,
    max_value: Decimal = MAX_MONEY,
) -> tuple[Decimal | None, str | None]:
    """Validate a currency amount string and return a rounded Decimal."""
    text = _clean_text(raw)
    if not text:
        return None, f"{field_label} is required."

    # Reject ambiguous commas/currency symbols rather than silently guessing
    if not re.fullmatch(r"-?\d+(\.\d+)?", text):
        return None, f"{field_label} must be a plain number (e.g., 12.50)."

    try:
        value = Decimal(text)
    except InvalidOperation:
        return None, f"{field_label} is not a valid number."

    if not value.is_finite():
        return None, f"{field_label} must be a finite number."

    # Enforce at most 2 decimal places so input isn't silently altered
    if value.as_tuple().exponent < -2:
        return None, f"{field_label} can have at most 2 decimal places."

    if value < ZERO:
        return None, f"{field_label} cannot be negative."
    if not allow_zero and value == ZERO:
        return None, f"{field_label} must be greater than zero."
    if value > max_value:
        return None, f"{field_label} cannot exceed {max_value:,.2f}."

    return round_money(value), None


def validate_integer(
    raw: Any,
    field_label: str,
    *,
    min_value: int = 0,
    max_value: int = MAX_QUANTITY,
) -> tuple[int | None, str | None]:
    """Validate a whole-number integer within inclusive bounds."""
    text = _clean_text(raw)
    if not text:
        return None, f"{field_label} is required."

    if not re.fullmatch(r"-?\d+", text):
        return None, f"{field_label} must be a whole number."

    value = int(text)
    if value < min_value:
        if min_value == 0:
            return None, f"{field_label} cannot be negative."
        return None, f"{field_label} must be at least {min_value}."
    if value > max_value:
        return None, f"{field_label} cannot exceed {max_value:,}."

    return value, None


def validate_date(
    raw: Any,
    field_label: str,
    *,
    allow_future: bool = False,
    today: date | None = None,
) -> tuple[date | None, str | None]:
    """Validate an ISO YYYY-MM-DD date string."""
    text = _clean_text(raw)
    if not text:
        return None, f"{field_label} is required."

    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None, f"{field_label} must use YYYY-MM-DD format."

    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return None, f"{field_label} is not a real calendar date."

    if parsed.year < 2000:
        return None, f"{field_label} must be on or after 2000-01-01."

    ref_today = today or date.today()
    if not allow_future and parsed > ref_today:
        return None, f"{field_label} cannot be in the future."

    return parsed, None


def validate_product_form(form: Mapping[str, Any]) -> ValidationResult:
    """Validate product creation or edit form data."""
    data: dict[str, Any] = {}
    errors: dict[str, str] = {}

    sku = _clean_text(form.get("sku")).upper()
    if not sku:
        errors["sku"] = "SKU is required."
    elif len(sku) > MAX_SKU_LENGTH:
        errors["sku"] = f"SKU cannot exceed {MAX_SKU_LENGTH} characters."
    elif not SKU_PATTERN.fullmatch(sku):
        errors["sku"] = "SKU may only contain letters, numbers, dots, underscores, and hyphens."
    else:
        data["sku"] = sku

    name = _clean_text(form.get("name"))
    if not name:
        errors["name"] = "Product name is required."
    elif len(name) > MAX_TEXT_LENGTH:
        errors["name"] = f"Product name cannot exceed {MAX_TEXT_LENGTH} characters."
    else:
        data["name"] = name

    purchase_cost, err = validate_money(form.get("purchase_cost"), "Purchase cost", allow_zero=True)
    if err:
        errors["purchase_cost"] = err
    else:
        data["purchase_cost"] = purchase_cost

    selling_price, err = validate_money(form.get("selling_price"), "Selling price", allow_zero=True)
    if err:
        errors["selling_price"] = err
    else:
        data["selling_price"] = selling_price

    extra_raw = _clean_text(form.get("extra_cost_per_unit"))
    if extra_raw == "":
        data["extra_cost_per_unit"] = ZERO
    else:
        extra_cost, err = validate_money(extra_raw, "Extra cost per unit", allow_zero=True)
        if err:
            errors["extra_cost_per_unit"] = err
        else:
            data["extra_cost_per_unit"] = extra_cost

    stock_qty, err = validate_integer(
        form.get("stock_quantity"), "Stock quantity", min_value=0, max_value=MAX_QUANTITY
    )
    if err:
        errors["stock_quantity"] = err
    else:
        data["stock_quantity"] = stock_qty

    reorder_raw = _clean_text(form.get("reorder_level"))
    if reorder_raw == "":
        data["reorder_level"] = None
    else:
        reorder_val, err = validate_integer(
            reorder_raw, "Reorder threshold", min_value=0, max_value=MAX_QUANTITY
        )
        if err:
            errors["reorder_level"] = err
        else:
            data["reorder_level"] = reorder_val

    return ValidationResult(data=data, errors=errors)


def validate_sale_form(
    form: Mapping[str, Any],
    *,
    today: date | None = None,
) -> ValidationResult:
    """Validate sale recording form data."""
    data: dict[str, Any] = {}
    errors: dict[str, str] = {}

    product_id, err = validate_integer(
        form.get("product_id"), "Product", min_value=1, max_value=1_000_000_000
    )
    if err:
        errors["product_id"] = "Please select a valid product."
    else:
        data["product_id"] = product_id

    quantity, err = validate_integer(
        form.get("quantity"), "Quantity", min_value=1, max_value=MAX_QUANTITY
    )
    if err:
        errors["quantity"] = err
    else:
        data["quantity"] = quantity

    actual_price, err = validate_money(
        form.get("actual_selling_price"), "Actual selling price", allow_zero=True
    )
    if err:
        errors["actual_selling_price"] = err
    else:
        data["actual_selling_price"] = actual_price

    sale_date, err = validate_date(
        form.get("sale_date"), "Sale date", allow_future=False, today=today
    )
    if err:
        errors["sale_date"] = err
    else:
        data["sale_date"] = sale_date

    return ValidationResult(data=data, errors=errors)


def validate_discount_form(form: Mapping[str, Any]) -> ValidationResult:
    """Validate discount simulator inputs."""
    data: dict[str, Any] = {}
    errors: dict[str, str] = {}

    purchase_cost, err = validate_money(form.get("purchase_cost"), "Purchase cost", allow_zero=True)
    if err:
        errors["purchase_cost"] = err
    else:
        data["purchase_cost"] = purchase_cost

    selling_price, err = validate_money(form.get("selling_price"), "Selling price", allow_zero=True)
    if err:
        errors["selling_price"] = err
    else:
        data["selling_price"] = selling_price

    extra_raw = _clean_text(form.get("extra_cost_per_unit"))
    if extra_raw == "":
        data["extra_cost_per_unit"] = ZERO
    else:
        extra_cost, err = validate_money(extra_raw, "Extra cost per unit", allow_zero=True)
        if err:
            errors["extra_cost_per_unit"] = err
        else:
            data["extra_cost_per_unit"] = extra_cost

    qty_raw = _clean_text(form.get("quantity"))
    if qty_raw == "":
        data["quantity"] = 1
    else:
        qty, err = validate_integer(qty_raw, "Quantity", min_value=1, max_value=MAX_QUANTITY)
        if err:
            errors["quantity"] = err
        else:
            data["quantity"] = qty

    discount_type = _clean_text(form.get("discount_type") or "percent").lower()
    if discount_type not in {"percent", "amount"}:
        errors["discount_type"] = "Discount type must be Percent (%) or Fixed Amount."
    else:
        data["discount_type"] = discount_type

    discount_raw = _clean_text(form.get("discount_value"))
    if not discount_raw:
        errors["discount_value"] = "Discount value is required."
    elif not re.fullmatch(r"-?\d+(\.\d+)?", discount_raw):
        errors["discount_value"] = "Discount value must be a plain number."
    else:
        try:
            d_val = Decimal(discount_raw)
        except InvalidOperation:
            errors["discount_value"] = "Discount value is invalid."
        else:
            if not d_val.is_finite():
                errors["discount_value"] = "Discount value must be finite."
            elif d_val.as_tuple().exponent < -2:
                errors["discount_value"] = "Discount value can have at most 2 decimal places."
            elif d_val < ZERO:
                errors["discount_value"] = "Discount value cannot be negative."
            elif discount_type == "percent" and d_val > HUNDRED:
                errors["discount_value"] = "Percentage discount must be between 0 and 100."
            elif (
                discount_type == "amount"
                and "selling_price" in data
                and d_val > data["selling_price"]
            ):
                errors["discount_value"] = "Fixed discount cannot exceed the selling price."
            else:
                data["discount_value"] = (
                    round_pct(d_val) if discount_type == "percent" else round_money(d_val)
                )

    return ValidationResult(data=data, errors=errors)


def validate_dead_stock_days(raw: Any, default: int = 90) -> tuple[int, str | None]:
    """Validate dead stock period in days; returns default with error if invalid."""
    text = _clean_text(raw)
    if not text:
        return default, None

    value, err = validate_integer(
        text,
        "Dead stock period (days)",
        min_value=MIN_DEAD_STOCK_DAYS,
        max_value=MAX_DEAD_STOCK_DAYS,
    )
    if err or value is None:
        return default, err
    return value, None


ADJUSTMENT_REASONS = (
    "Stock count",
    "Damaged / Expired",
    "Shrinkage / Loss",
    "Found / Surplus",
    "Supplier correction",
    "Other",
)


def validate_note(raw: Any, field_label: str = "Adjustment note") -> tuple[str, str | None]:
    """Validate an optional short movement note."""
    text = _clean_text(raw)
    if len(text) > MAX_NOTE_LENGTH:
        return "", f"{field_label} cannot exceed {MAX_NOTE_LENGTH} characters."
    return text, None


def validate_adjustment_reason(raw: Any, *, required: bool) -> tuple[str, str | None]:
    """Validate a structured stock adjustment reason."""
    text = _clean_text(raw)
    if not text:
        if required:
            return "", "Please select an adjustment reason when changing stock quantity."
        return "", None
    if text not in ADJUSTMENT_REASONS:
        return "", "Please select a valid adjustment reason."
    return text, None


def format_adjustment_note(reason: str, note: str) -> str:
    """Combine selected reason and optional free-text note for movement history."""
    clean_reason = reason.strip()
    clean_note = note.strip()
    if clean_reason and clean_note:
        return f"{clean_reason}: {clean_note}"
    return clean_reason or clean_note


def validate_reorder_threshold(raw: Any, default: int = 5) -> tuple[int, str | None]:
    """Validate the global default low-stock alert threshold (0 disables low-stock alerts)."""
    text = _clean_text(raw)
    if not text:
        return default, "Default reorder threshold is required."

    value, err = validate_integer(
        text,
        "Default reorder threshold",
        min_value=0,
        max_value=MAX_QUANTITY,
    )
    if err or value is None:
        return default, err
    return value, None


EMAIL_SIMPLE_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_supplier_form(form: Mapping[str, Any]) -> ValidationResult:
    """Validate supplier creation or edit form data."""
    data: dict[str, Any] = {}
    errors: dict[str, str] = {}

    name = _clean_text(form.get("name"))
    if not name:
        errors["name"] = "Supplier name is required."
    elif len(name) > MAX_TEXT_LENGTH:
        errors["name"] = f"Supplier name cannot exceed {MAX_TEXT_LENGTH} characters."
    else:
        data["name"] = name

    contact_name = _clean_text(form.get("contact_name"))
    if len(contact_name) > MAX_CONTACT_LENGTH:
        errors["contact_name"] = f"Contact name cannot exceed {MAX_CONTACT_LENGTH} characters."
    else:
        data["contact_name"] = contact_name

    email = _clean_text(form.get("email"))
    if email:
        if len(email) > MAX_CONTACT_LENGTH:
            errors["email"] = f"Email cannot exceed {MAX_CONTACT_LENGTH} characters."
        elif not EMAIL_SIMPLE_PATTERN.fullmatch(email):
            errors["email"] = "Please enter a valid email address."
        else:
            data["email"] = email
    else:
        data["email"] = ""

    phone = _clean_text(form.get("phone"))
    if len(phone) > 40:
        errors["phone"] = "Phone number cannot exceed 40 characters."
    else:
        data["phone"] = phone

    notes, note_err = validate_note(form.get("notes"), field_label="Notes")
    if note_err:
        errors["notes"] = note_err
    else:
        data["notes"] = notes

    return ValidationResult(data=data, errors=errors)


def validate_purchase_form(
    form: Mapping[str, Any],
    *,
    today: date | None = None,
) -> ValidationResult:
    """Validate purchase entry / edit form data."""
    data: dict[str, Any] = {}
    errors: dict[str, str] = {}

    supplier_id, err = validate_integer(
        form.get("supplier_id"), "Supplier", min_value=1, max_value=1_000_000_000
    )
    if err:
        errors["supplier_id"] = "Please select a valid supplier."
    else:
        data["supplier_id"] = supplier_id

    product_id, err = validate_integer(
        form.get("product_id"), "Product", min_value=1, max_value=1_000_000_000
    )
    if err:
        errors["product_id"] = "Please select a valid product."
    else:
        data["product_id"] = product_id

    quantity, err = validate_integer(
        form.get("quantity"), "Quantity", min_value=1, max_value=MAX_QUANTITY
    )
    if err:
        errors["quantity"] = err
    else:
        data["quantity"] = quantity

    unit_cost, err = validate_money(form.get("unit_cost"), "Unit cost", allow_zero=True)
    if err:
        errors["unit_cost"] = err
    else:
        data["unit_cost"] = unit_cost

    extra_raw = _clean_text(form.get("extra_cost_per_unit"))
    if extra_raw == "":
        data["extra_cost_per_unit"] = ZERO
    else:
        extra_cost, err = validate_money(extra_raw, "Extra cost per unit", allow_zero=True)
        if err:
            errors["extra_cost_per_unit"] = err
        else:
            data["extra_cost_per_unit"] = extra_cost

    reference_number = _clean_text(form.get("reference_number"))
    if len(reference_number) > MAX_REF_LENGTH:
        errors["reference_number"] = f"Reference number cannot exceed {MAX_REF_LENGTH} characters."
    else:
        data["reference_number"] = reference_number

    purchase_date, err = validate_date(
        form.get("purchase_date"), "Purchase date", allow_future=False, today=today
    )
    if err:
        errors["purchase_date"] = err
    else:
        data["purchase_date"] = purchase_date

    note, note_err = validate_note(form.get("note"), field_label="Note")
    if note_err:
        errors["note"] = note_err
    else:
        data["note"] = note

    return ValidationResult(data=data, errors=errors)
