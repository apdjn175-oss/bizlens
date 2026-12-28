"""Automated tests for BizLens Inventory Valuation calculations and routes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bizlens import create_app
from bizlens.calculations import calculate_inventory_valuation
from bizlens.config import TestConfig
from bizlens.db import (
    create_product,
    create_purchase,
    create_supplier,
    get_connection,
    list_inventory_movements,
    list_sales,
    record_sale,
)

@pytest.fixture()
def app(tmp_path: Path):
    db_file = tmp_path / "valuation_test.db"
    return create_app(TestConfig, DATABASE_PATH=str(db_file))


@pytest.fixture()
def client(app):
    return app.test_client()


def test_valuation_empty_catalog() -> None:
    report = calculate_inventory_valuation([])
    assert report.total_inventory_value == Decimal("0.00")
    assert report.total_purchase_cost_value == Decimal("0.00")
    assert report.total_extra_cost_value == Decimal("0.00")
    assert report.valued_items == []
    assert report.missing_cost_items == []
    assert report.product_count == 0
    assert report.is_partial is False


def test_valuation_exact_decimal_and_shares() -> None:
    products = [
        {
            "id": 1,
            "sku": "VAL-A",
            "name": "Classic Float Trap",
            "stock_quantity": 10,
            "purchase_cost": "0.10",
            "extra_cost_per_unit": "0.20",
            "selling_price": "1.00",
        },
        {
            "id": 2,
            "sku": "VAL-B",
            "name": "Bigger Item",
            "stock_quantity": 3,
            "purchase_cost": "2.00",
            "extra_cost_per_unit": "0.50",
            "selling_price": "6.00",
        },
        {
            "id": 3,
            "sku": "VAL-OUT",
            "name": "Out of Stock",
            "stock_quantity": 0,
            "purchase_cost": "15.00",
            "extra_cost_per_unit": "2.00",
            "selling_price": "30.00",
        },
    ]

    report = calculate_inventory_valuation(products)
    # VAL-A: 10 * 0.30 = 3.00; VAL-B: 3 * 2.50 = 7.50; VAL-OUT: 0 * 17.00 = 0.00
    assert report.total_inventory_value == Decimal("10.50")
    assert report.total_purchase_cost_value == Decimal("7.00")  # (10*0.10) + (3*2.00)
    assert report.total_extra_cost_value == Decimal("3.50")  # (10*0.20) + (3*0.50)
    assert report.total_retail_value == Decimal("28.00")
    assert report.total_stock_units == 13
    assert report.valued_units == 13
    assert report.out_of_stock_count == 1
    assert report.is_partial is False

    # Sorted by stock_value descending
    assert [i.sku for i in report.valued_items] == ["VAL-B", "VAL-A", "VAL-OUT"]
    assert report.valued_items[0].share_of_total_pct == Decimal("71.43")
    assert report.valued_items[1].share_of_total_pct == Decimal("28.57")
    assert report.valued_items[2].share_of_total_pct == Decimal("0.00")


def test_valuation_flags_missing_and_invalid_costs_without_treating_as_zero() -> None:
    products = [
        {
            "id": 1,
            "sku": "OK-1",
            "name": "Known Cost Item",
            "stock_quantity": 5,
            "purchase_cost": "10.00",
            "extra_cost_per_unit": "2.00",
            "selling_price": "20.00",
        },
        {
            "id": 2,
            "sku": "ZERO-1",
            "name": "Explicit Zero Cost",
            "stock_quantity": 4,
            "purchase_cost": "0.00",
            "extra_cost_per_unit": "0.00",
            "selling_price": "5.00",
        },
        {
            "id": 3,
            "sku": "MISS-NONE",
            "name": "Null Purchase Cost",
            "stock_quantity": 7,
            "purchase_cost": None,
            "extra_cost_per_unit": "1.00",
            "selling_price": "15.00",
        },
        {
            "id": 4,
            "sku": "MISS-BLANK",
            "name": "Blank Purchase Cost",
            "stock_quantity": 0,  # Out of stock with missing cost MUST still be flagged!
            "purchase_cost": "   ",
            "extra_cost_per_unit": "0.00",
            "selling_price": "10.00",
        },
        {
            "id": 5,
            "sku": "MISS-EXTRA",
            "name": "Corrupt Extra Cost",
            "stock_quantity": 2,
            "purchase_cost": "8.00",
            "extra_cost_per_unit": "invalid",
            "selling_price": "18.00",
        },
        {
            "id": 6,
            "sku": "MISS-NEG",
            "name": "Negative Cost",
            "stock_quantity": 3,
            "purchase_cost": "-4.00",
            "extra_cost_per_unit": "0.00",
            "selling_price": "10.00",
        },
    ]

    report = calculate_inventory_valuation(products)
    assert report.total_inventory_value == Decimal("60.00")  # Only OK-1 (5 * 12) + ZERO-1 (4 * 0)
    assert report.valued_units == 9  # OK-1 (5) + ZERO-1 (4)
    assert report.zero_cost_count == 1
    assert report.is_partial is True

    # Missing/invalid costs NEVER become $0.00 and are excluded from total
    assert report.missing_cost_units == 12  # 7 + 0 + 2 + 3
    assert {i.sku for i in report.missing_cost_items} == {
        "MISS-NONE",
        "MISS-BLANK",
        "MISS-EXTRA",
        "MISS-NEG",
    }
    for item in report.missing_cost_items:
        assert item.cost_status == "missing_cost"
        assert item.stock_value is None
        assert item.unit_cost is None
        assert item.missing_reason != ""


def test_valuation_does_not_alter_sales_purchases_or_movements(db_conn) -> None:
    sid = create_supplier(db_conn, name="Val Supplier")
    pid = create_product(
        db_conn,
        sku="KEEP-1",
        name="Snapshot Check",
        purchase_cost=Decimal("6.00"),
        selling_price=Decimal("15.00"),
        extra_cost_per_unit=Decimal("1.00"),
        stock_quantity=10,
    )
    record_sale(
        db_conn,
        product_id=pid,
        quantity=2,
        actual_selling_price=Decimal("15.00"),
        sale_date=date(2026, 12, 10),
    )
    # Receive purchase at a different cost ($9.50) — manual unit cost must stay $6.00
    create_purchase(
        db_conn,
        supplier_id=sid,
        product_id=pid,
        quantity=4,
        unit_cost=Decimal("9.50"),
        extra_cost_per_unit=Decimal("0.50"),
        reference_number="INV-VAL",
        purchase_date=date(2026, 12, 15),
        receive_now=True,
    )

    sales_before = list_sales(db_conn)
    moves_before, move_count_before, _ = list_inventory_movements(db_conn)

    # Run valuation using manual product cost ($6.00 + $1.00 = $7.00) * 12 units = $84.00
    rows = [
        {
            "id": pid,
            "sku": "KEEP-1",
            "name": "Snapshot Check",
            "stock_quantity": 12,
            "purchase_cost": "6.00",
            "extra_cost_per_unit": "1.00",
            "selling_price": "15.00",
        }
    ]
    report = calculate_inventory_valuation(rows)
    assert report.total_inventory_value == Decimal("84.00")

    # Sales snapshots and movement log are completely untouched
    assert list_sales(db_conn) == sales_before
    assert sales_before[0]["unit_purchase_cost"] == "6.00"
    moves_after, move_count_after, _ = list_inventory_movements(db_conn)
    assert move_count_after == move_count_before
    assert moves_after == moves_before


def test_valuation_route_empty_missing_filters_xss_and_csp(app, client) -> None:
    empty = client.get("/inventory-valuation/")
    assert empty.status_code == 200
    empty_html = empty.get_data(as_text=True)
    assert "No products to value yet" in empty_html
    assert "default-src 'self'" in empty.headers.get("Content-Security-Policy", "")
    assert "style-src 'self'" in empty.headers.get("Content-Security-Policy", "")
    assert "https://" not in empty_html and "http://" not in empty_html
    assert 'style="' not in empty_html.lower()

    xss_name = "<script>alert('val')</script>"
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        create_product(
            conn,
            sku="VAL-OK",
            name=xss_name,
            purchase_cost=Decimal("10.00"),
            selling_price=Decimal("25.00"),
            extra_cost_per_unit=Decimal("2.00"),
            stock_quantity=5,
        )
        create_product(
            conn,
            sku="VAL-ZERO",
            name="Free Promo Item",
            purchase_cost=Decimal("0.00"),
            selling_price=Decimal("4.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=10,
        )
        # Simulate a legacy/corrupt blank cost row directly in SQLite
        conn.execute(
            """
            INSERT INTO products (
                sku, name, purchase_cost, selling_price, extra_cost_per_unit,
                stock_quantity, reorder_level, created_at, updated_at
            ) VALUES ('VAL-MISS', 'Blank Cost Legacy', '', '12.00', '0.00', 6, NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/inventory-valuation/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Partial valuation:" in html
    assert "$60.00" in html  # 5 * (10 + 2)
    assert "Not valued" in html
    assert "VAL-MISS" in html
    assert "Explicit zero cost" in html
    assert xss_name not in html
    assert "&lt;script&gt;" in html

    # Filters
    only_missing = client.get("/inventory-valuation/?status=missing_cost").get_data(as_text=True)
    assert "VAL-MISS" in only_missing
    assert "VAL-OK" not in only_missing

    only_zero = client.get("/inventory-valuation/?status=zero_cost").get_data(as_text=True)
    assert "VAL-ZERO" in only_zero
    assert "VAL-OK" not in only_zero
    assert "VAL-MISS" not in only_zero

    search_resp = client.get("/inventory-valuation/?q=Blank").get_data(as_text=True)
    assert "VAL-MISS" in search_resp
    assert "VAL-OK" not in search_resp
