"""Unit tests for BizLens Decimal calculations."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from bizlens.calculations import (
    analyze_dead_stock,
    calculate_dashboard_summary,
    calculate_gross_profit,
    calculate_margin_pct,
    calculate_product_metrics,
    calculate_sale_metrics,
    calculate_unit_cost,
    format_money,
    simulate_discount,
    to_decimal,
)


def test_to_decimal_rejects_floats_booleans_and_non_finite() -> None:
    with pytest.raises(ValueError):
        to_decimal(10.5)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        to_decimal(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        to_decimal("NaN")
    with pytest.raises(ValueError):
        to_decimal("Infinity")
    with pytest.raises(ValueError):
        to_decimal("  ")
    assert to_decimal("19.99") == Decimal("19.99")


def test_unit_cost_profit_and_margin_exact_decimal() -> None:
    # Classic float trap: 0.1 + 0.2 = 0.30000000000000004 in IEEE 754
    unit_cost = calculate_unit_cost(Decimal("0.10"), Decimal("0.20"))
    assert unit_cost == Decimal("0.30")

    profit = calculate_gross_profit(Decimal("1.00"), unit_cost)
    assert profit == Decimal("0.70")

    margin = calculate_margin_pct(Decimal("1.00"), profit)
    assert margin == Decimal("70.00")


def test_margin_zero_revenue_returns_none() -> None:
    assert calculate_margin_pct(Decimal("0.00"), Decimal("-5.00")) is None
    assert calculate_margin_pct(Decimal("0.00"), Decimal("0.00")) is None


def test_product_metrics_zero_selling_price() -> None:
    metrics = calculate_product_metrics(
        purchase_cost=Decimal("10.00"),
        selling_price=Decimal("0.00"),
        extra_cost_per_unit=Decimal("2.50"),
        stock_quantity=4,
    )
    assert metrics.unit_cost == Decimal("12.50")
    assert metrics.unit_profit == Decimal("-12.50")
    assert metrics.margin_pct is None
    assert metrics.inventory_cost_value == Decimal("50.00")
    assert metrics.inventory_retail_value == Decimal("0.00")
    assert metrics.potential_profit == Decimal("-50.00")
    assert metrics.is_loss_making is True
    assert metrics.is_zero_price is True


def test_product_metrics_zero_cost_and_zero_stock() -> None:
    metrics = calculate_product_metrics(
        purchase_cost=Decimal("0.00"),
        selling_price=Decimal("15.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=0,
    )
    assert metrics.unit_cost == Decimal("0.00")
    assert metrics.unit_profit == Decimal("15.00")
    assert metrics.margin_pct == Decimal("100.00")
    assert metrics.inventory_cost_value == Decimal("0.00")
    assert metrics.is_loss_making is False
    assert metrics.is_zero_price is False


def test_sale_metrics_profit_and_zero_price_giveaway() -> None:
    normal = calculate_sale_metrics(
        quantity=3,
        actual_selling_price=Decimal("25.00"),
        unit_purchase_cost=Decimal("12.00"),
        unit_extra_cost=Decimal("3.00"),
    )
    assert normal.revenue == Decimal("75.00")
    assert normal.total_cost == Decimal("45.00")
    assert normal.gross_profit == Decimal("30.00")
    assert normal.margin_pct == Decimal("40.00")
    assert normal.is_loss_making is False

    giveaway = calculate_sale_metrics(
        quantity=2,
        actual_selling_price=Decimal("0.00"),
        unit_purchase_cost=Decimal("8.00"),
        unit_extra_cost=Decimal("1.00"),
    )
    assert giveaway.revenue == Decimal("0.00")
    assert giveaway.total_cost == Decimal("18.00")
    assert giveaway.gross_profit == Decimal("-18.00")
    assert giveaway.margin_pct is None
    assert giveaway.is_loss_making is True
    assert giveaway.is_zero_price is True


def test_dashboard_summary_empty_and_populated() -> None:
    empty = calculate_dashboard_summary([], [])
    assert empty.total_revenue == Decimal("0.00")
    assert empty.total_gross_profit == Decimal("0.00")
    assert empty.gross_margin_pct is None
    assert empty.inventory_value == Decimal("0.00")
    assert empty.product_count == 0
    assert empty.sales_count == 0

    products = [
        {
            "purchase_cost": "10.00",
            "selling_price": "20.00",
            "extra_cost_per_unit": "2.00",
            "stock_quantity": 5,
        },
        {
            "purchase_cost": "5.00",
            "selling_price": "15.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": 10,
        },
    ]
    sales = [
        {
            "quantity": 2,
            "actual_selling_price": "20.00",
            "unit_purchase_cost": "10.00",
            "unit_extra_cost": "2.00",
        },
        {
            "quantity": 1,
            "actual_selling_price": "4.00",
            "unit_purchase_cost": "5.00",
            "unit_extra_cost": "0.00",
        },
    ]
    summary = calculate_dashboard_summary(products, sales)
    assert summary.inventory_value == Decimal("110.00")  # (12*5) + (5*10)
    assert summary.inventory_retail_value == Decimal("250.00")  # (20*5) + (15*10)
    assert summary.total_revenue == Decimal("44.00")
    assert summary.total_cogs == Decimal("29.00")
    assert summary.total_gross_profit == Decimal("15.00")
    assert summary.gross_margin_pct == Decimal("34.09")
    assert summary.loss_sale_count == 1
    assert summary.total_units_sold == 3
    assert summary.total_stock_units == 15


def test_discount_simulator_profitable_breakeven_and_loss() -> None:
    # Landed cost = 60.00, price = 100.00 -> max safe discount = 40% ($40)
    prof = simulate_discount(
        purchase_cost=Decimal("55.00"),
        selling_price=Decimal("100.00"),
        extra_cost_per_unit=Decimal("5.00"),
        discount_type="percent",
        discount_value=Decimal("20"),
        quantity=2,
    )
    assert prof.discounted_price == Decimal("80.00")
    assert prof.unit_profit_before == Decimal("40.00")
    assert prof.unit_profit_after == Decimal("20.00")
    assert prof.total_profit_before == Decimal("80.00")
    assert prof.total_profit_after == Decimal("40.00")
    assert prof.profit_delta == Decimal("-40.00")
    assert prof.status == "profitable"
    assert prof.max_safe_discount_pct == Decimal("40.00")
    assert prof.units_needed_for_same_profit == 4

    even = simulate_discount(
        purchase_cost=Decimal("55.00"),
        selling_price=Decimal("100.00"),
        extra_cost_per_unit=Decimal("5.00"),
        discount_type="amount",
        discount_value=Decimal("40.00"),
        quantity=1,
    )
    assert even.discounted_price == Decimal("60.00")
    assert even.unit_profit_after == Decimal("0.00")
    assert even.status == "break_even"
    assert even.units_needed_for_same_profit is None

    loss = simulate_discount(
        purchase_cost=Decimal("55.00"),
        selling_price=Decimal("100.00"),
        extra_cost_per_unit=Decimal("5.00"),
        discount_type="percent",
        discount_value=Decimal("50"),
        quantity=3,
    )
    assert loss.discounted_price == Decimal("50.00")
    assert loss.unit_profit_after == Decimal("-10.00")
    assert loss.total_profit_after == Decimal("-30.00")
    assert loss.status == "loss"


def test_discount_simulator_zero_price_and_100_percent() -> None:
    zero_price = simulate_discount(
        purchase_cost=Decimal("5.00"),
        selling_price=Decimal("0.00"),
        extra_cost_per_unit=Decimal("1.00"),
        discount_type="percent",
        discount_value=Decimal("10"),
    )
    assert zero_price.discounted_price == Decimal("0.00")
    assert zero_price.effective_discount_pct is None
    assert zero_price.margin_after_pct is None
    assert zero_price.status == "loss"

    full_discount = simulate_discount(
        purchase_cost=Decimal("5.00"),
        selling_price=Decimal("20.00"),
        extra_cost_per_unit=Decimal("0.00"),
        discount_type="percent",
        discount_value=Decimal("100"),
    )
    assert full_discount.discounted_price == Decimal("0.00")
    assert full_discount.margin_after_pct is None
    assert full_discount.unit_profit_after == Decimal("-5.00")
    assert full_discount.status == "loss"


def test_discount_simulator_rejects_out_of_range() -> None:
    with pytest.raises(ValueError):
        simulate_discount(
            Decimal("10.00"), Decimal("20.00"), Decimal("0.00"), "percent", Decimal("101")
        )
    with pytest.raises(ValueError):
        simulate_discount(
            Decimal("10.00"), Decimal("20.00"), Decimal("0.00"), "amount", Decimal("25.00")
        )
    with pytest.raises(ValueError):
        simulate_discount(
            Decimal("10.00"), Decimal("20.00"), Decimal("0.00"), "percent", Decimal("-5")
        )


def test_dead_stock_distinguishes_no_sales_and_stale_stock() -> None:
    today = date(2026, 12, 28)
    rows = [
        {
            "id": 1,
            "sku": "NEVER-1",
            "name": "Never Sold Item",
            "purchase_cost": "10.00",
            "extra_cost_per_unit": "2.00",
            "stock_quantity": 5,
            "last_sale_date": None,
            "created_at": "2026-10-01",
        },
        {
            "id": 2,
            "sku": "STALE-1",
            "name": "Stale Item",
            "purchase_cost": "20.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": 3,
            "last_sale_date": "2026-09-29",  # Exactly 90 days ago
            "created_at": "2026-01-01",
        },
        {
            "id": 3,
            "sku": "ACTIVE-1",
            "name": "Active Item",
            "purchase_cost": "10.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": 4,
            "last_sale_date": "2026-09-30",  # 89 days ago -> NOT dead stock
            "created_at": "2026-01-01",
        },
        {
            "id": 4,
            "sku": "OUT-1",
            "name": "Out of Stock",
            "purchase_cost": "50.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": 0,
            "last_sale_date": None,
            "created_at": "2026-01-01",
        },
    ]

    report = analyze_dead_stock(rows, threshold_days=90, as_of=today)
    assert [i.sku for i in report.no_sales_items] == ["NEVER-1"]
    assert [i.sku for i in report.stale_items] == ["STALE-1"]
    assert report.no_sales_items[0].days_since_added == 88
    assert report.stale_items[0].days_since_last_sale == 90
    assert report.no_sales_tied_up_value == Decimal("60.00")
    assert report.stale_tied_up_value == Decimal("60.00")
    assert report.total_tied_up_value == Decimal("120.00")
    assert report.total_flagged_count == 2


def test_format_money_negative_and_commas() -> None:
    assert format_money(Decimal("1234.5")) == "$1,234.50"
    assert format_money(Decimal("-45.20")) == "-$45.20"
    assert format_money(Decimal("0"), symbol="₹") == "₹0.00"
