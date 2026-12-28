"""Automated tests for BizLens Inventory Movement History."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bizlens import create_app
from bizlens.config import TestConfig
from bizlens.db import (
    DuplicateSKUError,
    InsufficientStockError,
    create_product,
    create_products_bulk,
    delete_product,
    delete_sale,
    get_connection,
    get_product,
    init_db,
    list_inventory_movements,
    record_sale,
    update_product,
)
from bizlens.validators import validate_note

CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


@pytest.fixture()
def app(tmp_path: Path):
    db_file = tmp_path / "movements_test.db"
    return create_app(TestConfig, DATABASE_PATH=str(db_file))


@pytest.fixture()
def client(app):
    return app.test_client()


def _csrf(client, url: str = "/products/new") -> str:
    resp = client.get(url)
    assert resp.status_code == 200
    m = CSRF_RE.search(resp.get_data(as_text=True))
    assert m is not None
    return m.group(1)


def test_migration_creates_table_without_backfilling(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_movements.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sku TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            purchase_cost TEXT NOT NULL,
            selling_price TEXT NOT NULL,
            extra_cost_per_unit TEXT NOT NULL DEFAULT '0.00',
            stock_quantity INTEGER NOT NULL CHECK (stock_quantity >= 0),
            reorder_level INTEGER NULL CHECK (reorder_level >= 0),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO products (
            sku, name, purchase_cost, selling_price, extra_cost_per_unit,
            stock_quantity, reorder_level, created_at, updated_at
        ) VALUES ('OLD-1', 'Existing Product', '5.00', '10.00', '0.00', 12, NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    init_db(db_file)
    conn2 = get_connection(db_file)
    try:
        rows, total, _ = list_inventory_movements(conn2)
        assert rows == []
        assert total == 0
        assert get_product(conn2, 1)["sku"] == "OLD-1"
    finally:
        conn2.close()


def test_initial_stock_and_csv_import_and_rollback(db_conn) -> None:
    # Zero opening stock logs NO movement
    create_product(
        db_conn,
        sku="ZERO-1",
        name="Zero Opening",
        purchase_cost=Decimal("2.00"),
        selling_price=Decimal("5.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=0,
    )
    # Positive opening stock logs initial_stock
    create_product(
        db_conn,
        sku="OPEN-1",
        name="Opening Ten",
        purchase_cost=Decimal("2.00"),
        selling_price=Decimal("5.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=10,
    )

    rows, total, summary = list_inventory_movements(db_conn)
    assert total == 1
    assert rows[0]["reason"] == "initial_stock"
    assert rows[0]["stock_before"] == 0
    assert rows[0]["stock_after"] == 10
    assert rows[0]["quantity_change"] == 10
    assert summary["units_in"] == 10

    # Valid CSV bulk import logs csv_import only for positive opening stock
    create_products_bulk(
        db_conn,
        [
            {
                "sku": "CSV-A",
                "name": "Imported A",
                "purchase_cost": Decimal("1.00"),
                "selling_price": Decimal("3.00"),
                "extra_cost_per_unit": Decimal("0.00"),
                "stock_quantity": 7,
            },
            {
                "sku": "CSV-Z",
                "name": "Imported Zero",
                "purchase_cost": Decimal("1.00"),
                "selling_price": Decimal("3.00"),
                "extra_cost_per_unit": Decimal("0.00"),
                "stock_quantity": 0,
            },
        ],
    )
    rows_after, total_after, _ = list_inventory_movements(db_conn, reason="csv_import")
    assert total_after == 1
    assert rows_after[0]["product_sku"] == "CSV-A"
    assert rows_after[0]["quantity_change"] == 7
    assert "Imported via CSV" in rows_after[0]["note"]

    # Rollback on duplicate SKU must NOT persist any product or movement
    with pytest.raises(DuplicateSKUError):
        create_products_bulk(
            db_conn,
            [
                {
                    "sku": "ROLL-1",
                    "name": "Must Rollback",
                    "purchase_cost": Decimal("1.00"),
                    "selling_price": Decimal("3.00"),
                    "extra_cost_per_unit": Decimal("0.00"),
                    "stock_quantity": 99,
                },
                {
                    "sku": "CSV-A",  # Duplicate collision!
                    "name": "Duplicate Row",
                    "purchase_cost": Decimal("1.00"),
                    "selling_price": Decimal("3.00"),
                    "extra_cost_per_unit": Decimal("0.00"),
                    "stock_quantity": 5,
                },
            ],
        )
    _, total_after_fail, _ = list_inventory_movements(db_conn)
    assert total_after_fail == 2  # Still only OPEN-1 and CSV-A


def test_sale_and_sale_deleted_keep_sale_number_and_handle_rollbacks(db_conn) -> None:
    pid = create_product(
        db_conn,
        sku="BEANS-1",
        name="Coffee Beans",
        purchase_cost=Decimal("5.00"),
        selling_price=Decimal("12.00"),
        extra_cost_per_unit=Decimal("1.00"),
        stock_quantity=10,
    )

    # decrement_stock=False logs NO movement
    record_sale(
        db_conn,
        product_id=pid,
        quantity=3,
        actual_selling_price=Decimal("12.00"),
        sale_date=date(2026, 12, 10),
        decrement_stock=False,
    )
    _, count_after_demo, _ = list_inventory_movements(db_conn, reason="sale")
    assert count_after_demo == 0

    # Real sale decrements 10 -> 6 and logs Sale #2
    sale_id = record_sale(
        db_conn,
        product_id=pid,
        quantity=4,
        actual_selling_price=Decimal("12.00"),
        sale_date=date(2026, 12, 20),
    )
    assert get_product(db_conn, pid)["stock_quantity"] == 6

    # Oversell fails cleanly and logs NO extra movement
    with pytest.raises(InsufficientStockError):
        record_sale(
            db_conn,
            product_id=pid,
            quantity=7,
            actual_selling_price=Decimal("12.00"),
            sale_date=date(2026, 12, 21),
        )
    _, count_after_fail, _ = list_inventory_movements(db_conn, reason="sale")
    assert count_after_fail == 1

    # Delete sale restores 6 -> 10; BOTH sale and sale_deleted notes keep original sale number!
    delete_sale(db_conn, sale_id)
    assert get_product(db_conn, pid)["stock_quantity"] == 10

    all_rows, _, summary = list_inventory_movements(db_conn)
    by_reason = {r["reason"]: r for r in all_rows}
    assert f"Sale #{sale_id}" in by_reason["sale"]["note"]
    assert by_reason["sale"]["sale_id"] is None  # ON DELETE SET NULL
    assert by_reason["sale"]["quantity_change"] == -4
    assert by_reason["sale"]["stock_before"] == 10
    assert by_reason["sale"]["stock_after"] == 6

    assert f"Sale #{sale_id}" in by_reason["sale_deleted"]["note"]
    assert "deleted" in by_reason["sale_deleted"]["note"].lower()
    assert by_reason["sale_deleted"]["quantity_change"] == 4
    assert by_reason["sale_deleted"]["stock_before"] == 6
    assert by_reason["sale_deleted"]["stock_after"] == 10
    assert summary["net_change"] == 10  # +10 opening - 4 sale + 4 undo

    # Deleting product preserves movement history with product_id=NULL
    sale_id_2 = record_sale(
        db_conn,
        product_id=pid,
        quantity=2,
        actual_selling_price=Decimal("12.00"),
        sale_date=date(2026, 12, 22),
    )
    delete_product(db_conn, pid)

    rows_after_prod_del, total_after_prod_del, _ = list_inventory_movements(db_conn)
    assert total_after_prod_del == 4
    assert all(r["product_id"] is None for r in rows_after_prod_del)
    assert all(r["product_sku"] == "BEANS-1" for r in rows_after_prod_del)

    # Deleting a sale whose product is already deleted logs NO stock-restore movement
    delete_sale(db_conn, sale_id_2)
    _, total_after_orphan_del, _ = list_inventory_movements(db_conn)
    assert total_after_orphan_del == 4


def test_manual_adjustment_skips_zero_delta_and_rolls_back(db_conn) -> None:
    p1 = create_product(
        db_conn,
        sku="ADJ-1",
        name="Adjust Item",
        purchase_cost=Decimal("4.00"),
        selling_price=Decimal("10.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=10,
    )
    create_product(
        db_conn,
        sku="ADJ-2",
        name="Collision Target",
        purchase_cost=Decimal("4.00"),
        selling_price=Decimal("10.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=0,
    )

    # Editing price/name without changing stock logs NO movement
    update_product(
        db_conn,
        p1,
        sku="ADJ-1",
        name="Adjust Item Renamed",
        purchase_cost=Decimal("4.00"),
        selling_price=Decimal("11.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=10,
        adjustment_note="Ignored because qty unchanged",
    )
    _, adj_count, _ = list_inventory_movements(db_conn, reason="manual_adjustment")
    assert adj_count == 0

    # Changing stock logs manual_adjustment with note
    update_product(
        db_conn,
        p1,
        sku="ADJ-1",
        name="Adjust Item Renamed",
        purchase_cost=Decimal("4.00"),
        selling_price=Decimal("11.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=15,
        adjustment_note="Supplier delivery",
    )
    adj_rows, adj_count, _ = list_inventory_movements(db_conn, reason="manual_adjustment")
    assert adj_count == 1
    assert adj_rows[0]["quantity_change"] == 5
    assert adj_rows[0]["stock_before"] == 10
    assert adj_rows[0]["stock_after"] == 15
    assert adj_rows[0]["note"] == "Supplier delivery"

    # Failed update (DuplicateSKUError) rolls back stock & logs NO movement
    with pytest.raises(DuplicateSKUError):
        update_product(
            db_conn,
            p1,
            sku="ADJ-2",
            name="Should Fail",
            purchase_cost=Decimal("4.00"),
            selling_price=Decimal("11.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=99,
            adjustment_note="Must rollback",
        )
    assert get_product(db_conn, p1)["stock_quantity"] == 15
    _, adj_count_after_fail, _ = list_inventory_movements(db_conn, reason="manual_adjustment")
    assert adj_count_after_fail == 1


def test_validate_note_length_limit() -> None:
    assert validate_note("  Restock check  ") == ("Restock check", None)
    _, err = validate_note("x" * 201)
    assert err is not None


def test_movements_route_empty_filters_pagination_xss_and_csp(app, client) -> None:
    # Empty state & strict CSP headers
    empty_resp = client.get("/inventory-movements/")
    assert empty_resp.status_code == 200
    empty_html = empty_resp.get_data(as_text=True)
    assert "No inventory movements recorded yet" in empty_html
    assert "not backfilled" in empty_html
    assert "default-src 'self'" in empty_resp.headers.get("Content-Security-Policy", "")
    assert "style-src 'self'" in empty_resp.headers.get("Content-Security-Policy", "")
    assert "https://" not in empty_html
    assert "http://" not in empty_html
    assert 'style="' not in empty_html.lower()

    # Create product with XSS payload & test edit form Adjustment Note
    token = _csrf(client, "/products/new")
    xss_name = "<script>alert('mv')</script>"
    client.post(
        "/products/new",
        data={
            "csrf_token": token,
            "sku": "MV-1",
            "name": xss_name,
            "purchase_cost": "3.00",
            "selling_price": "9.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "100",
            "reorder_level": "",
        },
    )
    edit_html = client.get("/products/1/edit").get_data(as_text=True)
    assert "Adjustment Note" in edit_html

    # Update stock with XSS note via Edit form
    xss_note = "<img src=x onerror=alert(1)>"
    client.post(
        "/products/1/edit",
        data={
            "csrf_token": token,
            "sku": "MV-1",
            "name": xss_name,
            "purchase_cost": "3.00",
            "selling_price": "9.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "105",
            "expected_stock": "100",
            "reorder_level": "",
            "adjustment_reason": "Stock count",
            "adjustment_note": xss_note,
        },
    )

    # Seed 55 sales so total movements = 57 (page 1 = 50, page 2 = 7)
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        for i in range(55):
            record_sale(
                conn,
                product_id=1,
                quantity=1,
                actual_selling_price=Decimal("9.00"),
                sale_date=date(2026, 12, 20),
            )
    finally:
        conn.close()

    p1 = client.get("/inventory-movements/").get_data(as_text=True)
    assert "Page 1 of 2" in p1
    assert "Next &rarr;" in p1
    assert "57 total movement(s)" in p1

    p2 = client.get("/inventory-movements/?page=2").get_data(as_text=True)
    assert "Page 2 of 2" in p2
    assert "&larr; Previous" in p2
    assert xss_name not in p2
    assert "&lt;script&gt;" in p2
    assert xss_note not in p2
    assert "&lt;img src=x onerror=alert(1)&gt;" in p2

    # Filters
    adj_only = client.get("/inventory-movements/?reason=manual_adjustment").get_data(as_text=True)
    assert "Movement Log (1)" in adj_only

    sale_only = client.get("/inventory-movements/?reason=sale").get_data(as_text=True)
    assert "Movement Log (55)" in sale_only

    q_filter = client.get("/inventory-movements/?q=Opening").get_data(as_text=True)
    assert "Movement Log (1)" in q_filter

    # Invalid date range
    bad_range = client.get("/inventory-movements/?start=2026-12-31&end=2026-12-01").get_data(as_text=True)
    assert "Start date cannot be after end date." in bad_range
