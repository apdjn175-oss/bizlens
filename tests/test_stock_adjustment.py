"""Tests for Option B product stock adjustment, required reasons, and optimistic concurrency."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bizlens import create_app
from bizlens.config import TestConfig
from bizlens.db import (
    StaleStockError,
    create_product,
    get_connection,
    get_product,
    list_inventory_movements,
    record_sale,
    update_product,
)
from bizlens.validators import format_adjustment_note, validate_adjustment_reason

CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


@pytest.fixture()
def app(tmp_path: Path):
    db_file = tmp_path / "stock_adj_test.db"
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


def test_adjustment_reason_validator_and_note_formatting() -> None:
    assert validate_adjustment_reason("", required=False) == ("", None)
    val, err = validate_adjustment_reason("", required=True)
    assert val == "" and err is not None
    val_bad, err_bad = validate_adjustment_reason("Invented Reason", required=True)
    assert val_bad == "" and err_bad is not None
    assert validate_adjustment_reason("Stock count", required=True) == ("Stock count", None)

    assert format_adjustment_note("Stock count", "") == "Stock count"
    assert format_adjustment_note("Damaged / Expired", "Torn bag") == "Damaged / Expired: Torn bag"


def test_update_product_stale_stock_raises_and_rolls_back(db_conn) -> None:
    pid = create_product(
        db_conn,
        sku="CONC-1",
        name="Concurrent Item",
        purchase_cost=Decimal("5.00"),
        selling_price=Decimal("12.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=10,
    )
    # Sale occurs concurrently: 10 -> 7
    record_sale(
        db_conn,
        product_id=pid,
        quantity=3,
        actual_selling_price=Decimal("12.00"),
        sale_date=date(2026, 12, 20),
    )

    with pytest.raises(StaleStockError) as exc_info:
        update_product(
            db_conn,
            pid,
            sku="CONC-1",
            name="Should Not Save",
            purchase_cost=Decimal("5.00"),
            selling_price=Decimal("15.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=12,
            adjustment_note="Stock count",
            expected_stock=10,  # Stale!
        )
    assert exc_info.value.expected == 10
    assert exc_info.value.current == 7

    # Product name, price, stock, and movement log are completely preserved
    prod = get_product(db_conn, pid)
    assert prod["name"] == "Concurrent Item"
    assert prod["selling_price"] == "12.00"
    assert prod["stock_quantity"] == 7
    assert list_inventory_movements(db_conn, reason="manual_adjustment")[1] == 0


def test_edit_form_normal_edit_and_required_reason_on_stock_change(app, client) -> None:
    token = _csrf(client, "/products/new")
    client.post(
        "/products/new",
        data={
            "csrf_token": token,
            "sku": "ADJ-B1",
            "name": "Coffee Grinder",
            "purchase_cost": "20.00",
            "selling_price": "45.00",
            "extra_cost_per_unit": "2.00",
            "stock_quantity": "10",
            "reorder_level": "",
        },
    )

    # Edit page shows current system stock, variance preview hook, and expected_stock
    edit_page = client.get("/products/1/edit")
    assert edit_page.status_code == 200
    html = edit_page.get_data(as_text=True)
    assert "Current system stock:" in html
    assert 'name="expected_stock" value="10"' in html
    assert "data-variance-preview" in html
    assert "Adjustment Reason" in html
    assert "default-src 'self'" in edit_page.headers.get("Content-Security-Policy", "")
    assert 'style="' not in html.lower()

    # Normal edit (stock unchanged) succeeds WITHOUT adjustment reason & logs NO movement
    normal_edit = client.post(
        "/products/1/edit",
        data={
            "csrf_token": token,
            "sku": "ADJ-B1",
            "name": "Coffee Grinder Pro",
            "purchase_cost": "20.00",
            "selling_price": "49.00",
            "extra_cost_per_unit": "2.00",
            "stock_quantity": "10",
            "expected_stock": "10",
            "reorder_level": "",
            "adjustment_reason": "",
            "adjustment_note": "Ignored note",
        },
        follow_redirects=True,
    )
    assert normal_edit.status_code == 200
    assert "Coffee Grinder Pro" in normal_edit.get_data(as_text=True)

    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        assert list_inventory_movements(conn, reason="manual_adjustment")[1] == 0
    finally:
        conn.close()

    # Changing stock WITHOUT a reason is rejected server-side
    missing_reason = client.post(
        "/products/1/edit",
        data={
            "csrf_token": token,
            "sku": "ADJ-B1",
            "name": "Coffee Grinder Pro",
            "purchase_cost": "20.00",
            "selling_price": "49.00",
            "extra_cost_per_unit": "2.00",
            "stock_quantity": "8",
            "expected_stock": "10",
            "reorder_level": "",
            "adjustment_reason": "",
            "adjustment_note": "Dropped box",
        },
    )
    assert missing_reason.status_code == 200
    assert "Please select an adjustment reason" in missing_reason.get_data(as_text=True)

    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        assert get_product(conn, 1)["stock_quantity"] == 10
        assert list_inventory_movements(conn, reason="manual_adjustment")[1] == 0
    finally:
        conn.close()

    # Changing stock WITH reason + optional note succeeds and saves combined note
    adjusted = client.post(
        "/products/1/edit",
        data={
            "csrf_token": token,
            "sku": "ADJ-B1",
            "name": "Coffee Grinder Pro",
            "purchase_cost": "20.00",
            "selling_price": "49.00",
            "extra_cost_per_unit": "2.00",
            "stock_quantity": "8",
            "expected_stock": "10",
            "reorder_level": "",
            "adjustment_reason": "Damaged / Expired",
            "adjustment_note": "Cracked lid on shelf B",
        },
        follow_redirects=True,
    )
    assert adjusted.status_code == 200

    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        assert get_product(conn, 1)["stock_quantity"] == 8
        rows, count, _ = list_inventory_movements(conn, reason="manual_adjustment")
        assert count == 1
        assert rows[0]["stock_before"] == 10
        assert rows[0]["stock_after"] == 8
        assert rows[0]["quantity_change"] == -2
        assert rows[0]["note"] == "Damaged / Expired: Cracked lid on shelf B"
    finally:
        conn.close()


def test_edit_form_blocks_stale_update_after_concurrent_sale(app, client) -> None:
    token = _csrf(client, "/products/new")
    client.post(
        "/products/new",
        data={
            "csrf_token": token,
            "sku": "RACE-B",
            "name": "French Press",
            "purchase_cost": "10.00",
            "selling_price": "28.00",
            "extra_cost_per_unit": "1.00",
            "stock_quantity": "10",
            "reorder_level": "",
        },
    )

    # User opens edit page when stock is 10
    assert client.get("/products/1/edit").status_code == 200

    # Meanwhile, a sale of 3 units is recorded -> stock is now 7
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        record_sale(
            conn,
            product_id=1,
            quantity=3,
            actual_selling_price=Decimal("28.00"),
            sale_date=date.today(),
        )
    finally:
        conn.close()

    # Case A: User submits a stock adjustment based on stale expected_stock=10
    stale_adjust = client.post(
        "/products/1/edit",
        data={
            "csrf_token": token,
            "sku": "RACE-B",
            "name": "French Press",
            "purchase_cost": "10.00",
            "selling_price": "28.00",
            "extra_cost_per_unit": "1.00",
            "stock_quantity": "12",
            "expected_stock": "10",
            "reorder_level": "",
            "adjustment_reason": "Stock count",
            "adjustment_note": "Recounted shelf",
        },
    )
    assert stale_adjust.status_code == 409
    stale_html = stale_adjust.get_data(as_text=True)
    assert "Stale stock conflict:" in stale_html
    assert "expected 10, current system stock is 7" in stale_html
    assert "Reload and review" in stale_html

    # Case B: User edits ONLY the name and submits stale stock_quantity=10, expected_stock=10
    stale_name_edit = client.post(
        "/products/1/edit",
        data={
            "csrf_token": token,
            "sku": "RACE-B",
            "name": "French Press Deluxe",
            "purchase_cost": "10.00",
            "selling_price": "28.00",
            "extra_cost_per_unit": "1.00",
            "stock_quantity": "10",
            "expected_stock": "10",
            "reorder_level": "",
            "adjustment_reason": "",
            "adjustment_note": "",
        },
    )
    assert stale_name_edit.status_code == 409

    # Newer sale is completely intact; no manual adjustment logged; name unchanged!
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        prod = get_product(conn, 1)
        assert prod["stock_quantity"] == 7
        assert prod["name"] == "French Press"
        assert list_inventory_movements(conn, reason="manual_adjustment")[1] == 0
    finally:
        conn.close()

    # Case C: Missing expected_stock is rejected with 409
    missing_exp = client.post(
        "/products/1/edit",
        data={
            "csrf_token": token,
            "sku": "RACE-B",
            "name": "French Press",
            "purchase_cost": "10.00",
            "selling_price": "28.00",
            "extra_cost_per_unit": "1.00",
            "stock_quantity": "7",
            "reorder_level": "",
        },
    )
    assert missing_exp.status_code == 409
