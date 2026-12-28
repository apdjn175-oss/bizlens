"""Unit tests for BizLens server-side validators."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from bizlens.validators import (
    validate_date,
    validate_dead_stock_days,
    validate_discount_form,
    validate_integer,
    validate_money,
    validate_product_form,
    validate_sale_form,
)


def test_validate_money_accepts_valid_and_rejects_bad_inputs() -> None:
    assert validate_money("0", "Price") == (Decimal("0.00"), None)
    assert validate_money("19.5", "Price") == (Decimal("19.50"), None)
    assert validate_money("100.25", "Price") == (Decimal("100.25"), None)

    for bad in ["", "-1.00", "abc", "$10", "1,000.00", "1.234", "NaN", "1e5"]:
        val, err = validate_money(bad, "Price")
        assert val is None
        assert err is not None


def test_validate_integer_bounds() -> None:
    assert validate_integer("0", "Stock", min_value=0) == (0, None)
    assert validate_integer("42", "Stock", min_value=1) == (42, None)

    for bad in ["", "-1", "1.5", "ten"]:
        val, err = validate_integer(bad, "Stock", min_value=0)
        assert val is None
        assert err is not None

    val, err = validate_integer("0", "Quantity", min_value=1)
    assert val is None and err is not None


def test_validate_date_rejects_future_and_invalid() -> None:
    today = date(2026, 12, 28)
    assert validate_date("2026-12-28", "Sale date", today=today) == (today, None)

    for bad in ["", "28-12-2026", "2026-02-30", "1999-12-31", "2026-12-29"]:
        val, err = validate_date(bad, "Sale date", today=today)
        assert val is None
        assert err is not None


def test_validate_product_form_valid_and_invalid() -> None:
    good = validate_product_form(
        {
            "sku": "coffee-01",
            "name": "House Blend Beans 500g",
            "purchase_cost": "6.50",
            "selling_price": "12.00",
            "extra_cost_per_unit": "",
            "stock_quantity": "20",
        }
    )
    assert good.is_valid
    assert good.data["sku"] == "COFFEE-01"
    assert good.data["extra_cost_per_unit"] == Decimal("0.00")

    bad = validate_product_form(
        {
            "sku": "BAD SKU!",
            "name": "",
            "purchase_cost": "-5",
            "selling_price": "12.345",
            "extra_cost_per_unit": "abc",
            "stock_quantity": "2.5",
        }
    )
    assert not bad.is_valid
    assert set(bad.errors.keys()) == {
        "sku",
        "name",
        "purchase_cost",
        "selling_price",
        "extra_cost_per_unit",
        "stock_quantity",
    }


def test_validate_sale_form() -> None:
    today = date(2026, 12, 28)
    good = validate_sale_form(
        {
            "product_id": "1",
            "quantity": "3",
            "actual_selling_price": "0.00",
            "sale_date": "2026-12-20",
        },
        today=today,
    )
    assert good.is_valid
    assert good.data["actual_selling_price"] == Decimal("0.00")

    bad = validate_sale_form(
        {
            "product_id": "0",
            "quantity": "0",
            "actual_selling_price": "-2.00",
            "sale_date": "2027-01-01",
        },
        today=today,
    )
    assert not bad.is_valid
    assert set(bad.errors.keys()) == {
        "product_id",
        "quantity",
        "actual_selling_price",
        "sale_date",
    }


def test_validate_discount_form_percent_and_amount() -> None:
    too_high_pct = validate_discount_form(
        {
            "purchase_cost": "10",
            "selling_price": "20",
            "extra_cost_per_unit": "0",
            "discount_type": "percent",
            "discount_value": "110",
            "quantity": "1",
        }
    )
    assert not too_high_pct.is_valid
    assert "discount_value" in too_high_pct.errors

    too_high_amt = validate_discount_form(
        {
            "purchase_cost": "10",
            "selling_price": "20",
            "extra_cost_per_unit": "0",
            "discount_type": "amount",
            "discount_value": "21",
            "quantity": "1",
        }
    )
    assert not too_high_amt.is_valid
    assert "discount_value" in too_high_amt.errors


def test_validate_dead_stock_days() -> None:
    assert validate_dead_stock_days("", default=90) == (90, None)
    assert validate_dead_stock_days("45", default=90) == (45, None)
    days, err = validate_dead_stock_days("0", default=90)
    assert days == 90 and err is not None
    days, err = validate_dead_stock_days("5000", default=90)
    assert days == 90 and err is not None
