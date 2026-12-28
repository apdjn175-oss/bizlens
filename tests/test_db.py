"""Tests for BizLens parameterized SQLite database layer and demo loader."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from bizlens.db import (
    DuplicateSKUError,
    InsufficientStockError,
    ProductNotFoundError,
    SaleNotFoundError,
    count_records,
    create_product,
    delete_product,
    delete_sale,
    get_product,
    list_products,
    list_products_with_last_sale,
    list_sales,
    record_sale,
    update_product,
)
from bizlens.demo_data import DemoDataRefusedError, load_demo_data


def test_product_crud_and_case_insensitive_duplicate_sku(db_conn) -> None:
    pid = create_product(
        db_conn,
        sku="tea-01",
        name="Green Tea Tin",
        purchase_cost=Decimal("4.00"),
        selling_price=Decimal("10.00"),
        extra_cost_per_unit=Decimal("0.50"),
        stock_quantity=20,
    )
    prod = get_product(db_conn, pid)
    assert prod is not None
    assert prod["sku"] == "TEA-01"
    assert prod["purchase_cost"] == "4.00"
    assert prod["extra_cost_per_unit"] == "0.50"

    with pytest.raises(DuplicateSKUError):
        create_product(
            db_conn,
            sku="TEA-01",
            name="Duplicate",
            purchase_cost=Decimal("1.00"),
            selling_price=Decimal("2.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=1,
        )

    update_product(
        db_conn,
        pid,
        sku="TEA-01-V2",
        name="Green Tea Tin Large",
        purchase_cost=Decimal("5.00"),
        selling_price=Decimal("12.00"),
        extra_cost_per_unit=Decimal("1.00"),
        stock_quantity=15,
    )
    updated = get_product(db_conn, pid)
    assert updated is not None
    assert updated["sku"] == "TEA-01-V2"
    assert updated["stock_quantity"] == 15

    assert len(list_products(db_conn, search="Large")) == 1
    assert len(list_products(db_conn, search="'; DROP TABLE products; --")) == 0

    delete_product(db_conn, pid)
    assert get_product(db_conn, pid) is None

    with pytest.raises(ProductNotFoundError):
        delete_product(db_conn, pid)


def test_sale_snapshots_cost_decrements_stock_and_preserves_history(db_conn) -> None:
    pid = create_product(
        db_conn,
        sku="MUG-01",
        name="Ceramic Mug",
        purchase_cost=Decimal("3.00"),
        selling_price=Decimal("9.00"),
        extra_cost_per_unit=Decimal("1.00"),
        stock_quantity=10,
    )

    sale_id = record_sale(
        db_conn,
        product_id=pid,
        quantity=4,
        actual_selling_price=Decimal("8.50"),
        sale_date=date(2026, 12, 20),
    )
    prod = get_product(db_conn, pid)
    assert prod is not None and prod["stock_quantity"] == 6

    # Editing product cost later must NOT alter historical sale snapshot
    update_product(
        db_conn,
        pid,
        sku="MUG-01",
        name="Ceramic Mug",
        purchase_cost=Decimal("5.00"),
        selling_price=Decimal("12.00"),
        extra_cost_per_unit=Decimal("1.50"),
        stock_quantity=6,
    )
    sales = list_sales(db_conn)
    assert len(sales) == 1
    assert sales[0]["id"] == sale_id
    assert sales[0]["unit_purchase_cost"] == "3.00"
    assert sales[0]["unit_extra_cost"] == "1.00"

    # Prevent overselling
    with pytest.raises(InsufficientStockError):
        record_sale(
            db_conn,
            product_id=pid,
            quantity=7,
            actual_selling_price=Decimal("12.00"),
            sale_date=date(2026, 12, 21),
        )
    assert get_product(db_conn, pid)["stock_quantity"] == 6

    # Deleting product preserves historical sale record with product_id=NULL
    delete_product(db_conn, pid)
    sales_after = list_sales(db_conn)
    assert len(sales_after) == 1
    assert sales_after[0]["product_id"] is None
    assert sales_after[0]["product_sku"] == "MUG-01"


def test_delete_sale_restores_stock(db_conn) -> None:
    pid = create_product(
        db_conn,
        sku="PEN-01",
        name="Gel Pen",
        purchase_cost=Decimal("0.50"),
        selling_price=Decimal("2.00"),
        extra_cost_per_unit=Decimal("0.10"),
        stock_quantity=10,
    )
    sale_id = record_sale(
        db_conn,
        product_id=pid,
        quantity=3,
        actual_selling_price=Decimal("2.00"),
        sale_date=date(2026, 12, 22),
    )
    assert get_product(db_conn, pid)["stock_quantity"] == 7

    delete_sale(db_conn, sale_id)
    assert get_product(db_conn, pid)["stock_quantity"] == 10
    assert list_sales(db_conn) == []

    with pytest.raises(SaleNotFoundError):
        delete_sale(db_conn, sale_id)


def test_demo_loader_is_safe_and_idempotent_with_reset(db_conn) -> None:
    p_count, s_count = load_demo_data(db_conn, today=date(2026, 12, 28))
    assert p_count == 10
    assert s_count == 13
    assert count_records(db_conn) == (10, 13)

    with pytest.raises(DemoDataRefusedError):
        load_demo_data(db_conn, reset=False)

    # Reset cleanly replaces without duplication
    p2, s2 = load_demo_data(db_conn, reset=True, today=date(2026, 12, 28))
    assert (p2, s2) == (10, 13)
    assert count_records(db_conn) == (10, 13)

    rows = list_products_with_last_sale(db_conn)
    assert len(rows) == 10
