"""Automated tests for BizLens Purchase & Supplier Management."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bizlens import create_app
from bizlens.calculations import calculate_sale_metrics
from bizlens.config import TestConfig
from bizlens.db import (
    DuplicateSupplierError,
    InsufficientStockError,
    InvalidPurchaseStateError,
    create_product,
    create_purchase,
    create_supplier,
    delete_purchase,
    delete_supplier,
    find_duplicate_purchases,
    get_connection,
    get_product,
    get_purchase,
    init_db,
    list_inventory_movements,
    list_purchases,
    list_sales,
    list_suppliers,
    receive_purchase,
    record_sale,
    reverse_purchase,
    update_purchase,
    update_supplier,
)
from bizlens.validators import validate_purchase_form, validate_supplier_form

CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


@pytest.fixture()
def app(tmp_path: Path):
    db_file = tmp_path / "purchases_test.db"
    return create_app(TestConfig, DATABASE_PATH=str(db_file))


@pytest.fixture()
def client(app):
    return app.test_client()


def _csrf(client, url: str = "/suppliers/new") -> str:
    resp = client.get(url)
    assert resp.status_code == 200
    m = CSRF_RE.search(resp.get_data(as_text=True))
    assert m is not None
    return m.group(1)


def test_migration_rebuilds_inventory_movements_preserving_ids_notes_and_fks(tmp_path: Path) -> None:
    db_file = tmp_path / "pre_purchases.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;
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
        CREATE TABLE sales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NULL,
            product_sku TEXT NOT NULL,
            product_name TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            actual_selling_price TEXT NOT NULL,
            unit_purchase_cost TEXT NOT NULL,
            unit_extra_cost TEXT NOT NULL,
            sale_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE SET NULL
        );
        CREATE TABLE inventory_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NULL,
            product_sku TEXT NOT NULL,
            product_name TEXT NOT NULL,
            sale_id INTEGER NULL,
            reason TEXT NOT NULL CHECK (
                reason IN ('sale', 'sale_deleted', 'manual_adjustment', 'initial_stock', 'csv_import')
            ),
            quantity_change INTEGER NOT NULL CHECK (quantity_change != 0),
            stock_before INTEGER NOT NULL CHECK (stock_before >= 0),
            stock_after INTEGER NOT NULL CHECK (stock_after >= 0),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (stock_after = stock_before + quantity_change),
            FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE SET NULL,
            FOREIGN KEY (sale_id) REFERENCES sales(id) ON DELETE SET NULL
        );
        INSERT INTO products (id, sku, name, purchase_cost, selling_price, extra_cost_per_unit, stock_quantity, created_at, updated_at)
        VALUES (7, 'MIG-1', 'Legacy SKU', '4.00', '10.00', '0.50', 8, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO sales (id, product_id, product_sku, product_name, quantity, actual_selling_price, unit_purchase_cost, unit_extra_cost, sale_date, created_at)
        VALUES (42, 7, 'MIG-1', 'Legacy SKU', 2, '10.00', '4.00', '0.50', '2026-12-01', '2026-12-01T10:00:00Z');
        INSERT INTO inventory_movements (id, product_id, product_sku, product_name, sale_id, reason, quantity_change, stock_before, stock_after, note, created_at)
        VALUES (101, 7, 'MIG-1', 'Legacy SKU', NULL, 'initial_stock', 10, 0, 10, 'Opening stock', '2026-01-01T00:00:00Z');
        INSERT INTO inventory_movements (id, product_id, product_sku, product_name, sale_id, reason, quantity_change, stock_before, stock_after, note, created_at)
        VALUES (105, 7, 'MIG-1', 'Legacy SKU', 42, 'sale', -2, 10, 8, 'Sale #42 (2026-12-01)', '2026-12-01T10:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    init_db(db_file)
    conn2 = get_connection(db_file)
    try:
        assert conn2.execute("PRAGMA foreign_key_check;").fetchall() == []
        rows, total, _ = list_inventory_movements(conn2)
        assert total == 2
        by_id = {r["id"]: r for r in rows}
        assert set(by_id.keys()) == {101, 105}
        assert by_id[101]["note"] == "Opening stock"
        assert by_id[101]["purchase_id"] is None
        assert by_id[105]["sale_id"] == 42
        assert by_id[105]["note"] == "Sale #42 (2026-12-01)"

        # Verify new purchase_received movement reason is now accepted
        sid = create_supplier(conn2, name="Acme Supply")
        pid_buy = create_purchase(
            conn2,
            supplier_id=sid,
            product_id=7,
            quantity=5,
            unit_cost=Decimal("4.25"),
            extra_cost_per_unit=Decimal("0.25"),
            reference_number="INV-99",
            purchase_date=date(2026, 12, 15),
            receive_now=True,
        )
        assert get_product(conn2, 7)["stock_quantity"] == 13
        recv_rows, recv_total, _ = list_inventory_movements(conn2, reason="purchase_received")
        assert recv_total == 1
        assert recv_rows[0]["purchase_id"] == pid_buy
    finally:
        conn2.close()


def test_supplier_crud_and_snapshot_preservation(db_conn) -> None:
    sid = create_supplier(
        db_conn,
        name="Northwind Supply",
        contact_name="Maya Patel",
        email="orders@example.com",
        phone="555-0101",
        notes="Net 15",
    )
    with pytest.raises(DuplicateSupplierError):
        create_supplier(db_conn, name="northwind supply")

    update_supplier(
        db_conn,
        sid,
        name="Northwind Wholesale",
        contact_name="Maya Patel",
        email="buyer@example.com",
        phone="555-0102",
        notes="Net 30",
    )
    assert len(list_suppliers(db_conn, search="Wholesale")) == 1

    pid = create_product(
        db_conn,
        sku="SUP-1",
        name="Sample SKU",
        purchase_cost=Decimal("5.00"),
        selling_price=Decimal("12.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=2,
    )
    buy_id = create_purchase(
        db_conn,
        supplier_id=sid,
        product_id=pid,
        quantity=10,
        unit_cost=Decimal("4.50"),
        extra_cost_per_unit=Decimal("0.50"),
        reference_number="PO-10",
        purchase_date=date(2026, 12, 10),
        receive_now=True,
    )
    s_list = list_suppliers(db_conn)
    assert s_list[0]["purchase_count"] == 1
    assert s_list[0]["received_spend"] == Decimal("50.00")

    # Deleting supplier preserves purchase snapshot with supplier_id=NULL
    delete_supplier(db_conn, sid)
    p = get_purchase(db_conn, buy_id)
    assert p is not None
    assert p["supplier_id"] is None
    assert p["supplier_name"] == "Northwind Wholesale"


def test_ordered_receive_idempotent_and_cost_neutral(db_conn) -> None:
    sid = create_supplier(db_conn, name="Roast Distributors")
    pid = create_product(
        db_conn,
        sku="COF-1",
        name="Coffee 500g",
        purchase_cost=Decimal("6.00"),
        selling_price=Decimal("15.00"),
        extra_cost_per_unit=Decimal("1.00"),
        stock_quantity=10,
    )
    # Record a historical sale BEFORE purchase
    record_sale(
        db_conn,
        product_id=pid,
        quantity=2,
        actual_selling_price=Decimal("15.00"),
        sale_date=date(2026, 12, 5),
    )
    assert get_product(db_conn, pid)["stock_quantity"] == 8
    sales_before = list_sales(db_conn)
    profit_before = calculate_sale_metrics(
        sales_before[0]["quantity"],
        Decimal(sales_before[0]["actual_selling_price"]),
        Decimal(sales_before[0]["unit_purchase_cost"]),
        Decimal(sales_before[0]["unit_extra_cost"]),
    ).gross_profit

    # Save as ordered -> NO stock change, NO purchase movement
    buy_id = create_purchase(
        db_conn,
        supplier_id=sid,
        product_id=pid,
        quantity=12,
        unit_cost=Decimal("9.50"),  # Different cost!
        extra_cost_per_unit=Decimal("2.00"),
        reference_number="INV-501",
        purchase_date=date(2026, 12, 12),
        receive_now=False,
    )
    assert get_product(db_conn, pid)["stock_quantity"] == 8
    assert list_inventory_movements(db_conn, reason="purchase_received")[1] == 0

    # Mark received -> adds stock, logs purchase_received, leaves product cost & sales profit untouched!
    receive_purchase(db_conn, buy_id)
    prod = get_product(db_conn, pid)
    assert prod["stock_quantity"] == 20
    assert prod["purchase_cost"] == "6.00"
    assert prod["extra_cost_per_unit"] == "1.00"

    sales_after = list_sales(db_conn)
    profit_after = calculate_sale_metrics(
        sales_after[0]["quantity"],
        Decimal(sales_after[0]["actual_selling_price"]),
        Decimal(sales_after[0]["unit_purchase_cost"]),
        Decimal(sales_after[0]["unit_extra_cost"]),
    ).gross_profit
    assert profit_after == profit_before

    recv_rows, recv_count, _ = list_inventory_movements(db_conn, reason="purchase_received")
    assert recv_count == 1
    assert recv_rows[0]["quantity_change"] == 12
    assert recv_rows[0]["stock_before"] == 8
    assert recv_rows[0]["stock_after"] == 20
    assert f"Purchase #{buy_id} received (Ref: INV-501)" == recv_rows[0]["note"]

    # Idempotency: second receive MUST raise InvalidPurchaseStateError and NOT add stock again
    with pytest.raises(InvalidPurchaseStateError):
        receive_purchase(db_conn, buy_id)
    assert get_product(db_conn, pid)["stock_quantity"] == 20
    assert list_inventory_movements(db_conn, reason="purchase_received")[1] == 1


def test_reverse_preserves_history_and_blocks_insufficient_stock(db_conn) -> None:
    sid = create_supplier(db_conn, name="Glassware Co")
    pid = create_product(
        db_conn,
        sku="MUG-9",
        name="Travel Mug",
        purchase_cost=Decimal("5.00"),
        selling_price=Decimal("14.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=0,
    )
    buy_id = create_purchase(
        db_conn,
        supplier_id=sid,
        product_id=pid,
        quantity=10,
        unit_cost=Decimal("5.00"),
        extra_cost_per_unit=Decimal("0.50"),
        reference_number="INV-77",
        purchase_date=date(2026, 12, 14),
        receive_now=True,
    )
    assert get_product(db_conn, pid)["stock_quantity"] == 10

    # Received purchases CANNOT be edited or deleted
    with pytest.raises(InvalidPurchaseStateError):
        update_purchase(
            db_conn,
            buy_id,
            supplier_id=sid,
            product_id=pid,
            quantity=5,
            unit_cost=Decimal("5.00"),
            extra_cost_per_unit=Decimal("0.00"),
            purchase_date=date(2026, 12, 14),
        )
    with pytest.raises(InvalidPurchaseStateError):
        delete_purchase(db_conn, buy_id)

    # Sell 3 units so only 7 remain -> reversing 10 MUST fail and roll back cleanly
    record_sale(
        db_conn,
        product_id=pid,
        quantity=3,
        actual_selling_price=Decimal("14.00"),
        sale_date=date(2026, 12, 15),
    )
    with pytest.raises(InsufficientStockError):
        reverse_purchase(db_conn, buy_id)
    assert get_purchase(db_conn, buy_id)["status"] == "received"
    assert get_product(db_conn, pid)["stock_quantity"] == 7
    assert list_inventory_movements(db_conn, reason="purchase_reversed")[1] == 0

    # Restore stock to 10 via adjustment, then reversal succeeds and preserves history!
    buy_id_2 = create_purchase(
        db_conn,
        supplier_id=sid,
        product_id=pid,
        quantity=4,
        unit_cost=Decimal("5.00"),
        extra_cost_per_unit=Decimal("0.00"),
        reference_number="INV-78",
        purchase_date=date(2026, 12, 16),
        receive_now=True,
    )
    assert get_product(db_conn, pid)["stock_quantity"] == 11
    reverse_purchase(db_conn, buy_id_2)

    assert get_product(db_conn, pid)["stock_quantity"] == 7
    rev_purchase = get_purchase(db_conn, buy_id_2)
    assert rev_purchase is not None
    assert rev_purchase["status"] == "reversed"
    assert rev_purchase["reversed_at"] is not None

    rev_rows, rev_count, _ = list_inventory_movements(db_conn, reason="purchase_reversed")
    assert rev_count == 1
    assert rev_rows[0]["quantity_change"] == -4
    assert rev_rows[0]["purchase_id"] == buy_id_2
    assert f"Purchase #{buy_id_2} reversed (Ref: INV-78)" == rev_rows[0]["note"]

    # Double-reverse fails cleanly
    with pytest.raises(InvalidPurchaseStateError):
        reverse_purchase(db_conn, buy_id_2)


def test_duplicate_detection_rules_and_validators(db_conn) -> None:
    sid = create_supplier(db_conn, name="Dup Vendor")
    p1 = create_product(
        db_conn,
        sku="D-1",
        name="Item 1",
        purchase_cost=Decimal("1.00"),
        selling_price=Decimal("3.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=0,
    )
    p2 = create_product(
        db_conn,
        sku="D-2",
        name="Item 2",
        purchase_cost=Decimal("1.00"),
        selling_price=Decimal("3.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=0,
    )
    create_purchase(
        db_conn,
        supplier_id=sid,
        product_id=p1,
        quantity=5,
        unit_cost=Decimal("1.00"),
        extra_cost_per_unit=Decimal("0.00"),
        reference_number="INV-100",
        purchase_date=date(2026, 12, 10),
    )

    # Matching supplier, product, ref (case-insensitive), date -> flagged!
    assert len(
        find_duplicate_purchases(
            db_conn,
            supplier_id=sid,
            product_id=p1,
            reference_number="inv-100",
            purchase_date=date(2026, 12, 10),
        )
    ) == 1
    # Different product on same invoice -> allowed without warning
    assert find_duplicate_purchases(
        db_conn,
        supplier_id=sid,
        product_id=p2,
        reference_number="INV-100",
        purchase_date=date(2026, 12, 10),
    ) == []
    # Empty reference number -> never flagged
    assert find_duplicate_purchases(
        db_conn,
        supplier_id=sid,
        product_id=p1,
        reference_number="",
        purchase_date=date(2026, 12, 10),
    ) == []

    bad_supplier = validate_supplier_form({"name": "", "email": "not-an-email"})
    assert not bad_supplier.is_valid
    assert "name" in bad_supplier.errors and "email" in bad_supplier.errors

    bad_purchase = validate_purchase_form(
        {
            "supplier_id": "",
            "product_id": "1",
            "quantity": "0",
            "unit_cost": "-1.00",
            "extra_cost_per_unit": "0",
            "purchase_date": "2026-12-10",
        },
        today=date(2026, 12, 28),
    )
    assert not bad_purchase.is_valid
    assert "supplier_id" in bad_purchase.errors
    assert "quantity" in bad_purchase.errors
    assert "unit_cost" in bad_purchase.errors


def test_routes_csrf_duplicate_confirm_xss_csp_and_stock_alerts_order_link(app, client) -> None:
    # Empty states, strict CSP, zero external URLs
    for url in ["/suppliers/", "/purchases/"]:
        resp = client.get(url)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "default-src 'self'" in resp.headers.get("Content-Security-Policy", "")
        assert "style-src 'self'" in resp.headers.get("Content-Security-Policy", "")
        assert "https://" not in html and "http://" not in html
        assert 'style="' not in html.lower()

    # CSRF blocks mutating endpoints
    assert client.post("/suppliers/new", data={"name": "No CSRF"}).status_code == 400
    assert client.post("/purchases/", data={"supplier_id": "1"}).status_code == 400
    assert client.post("/purchases/1/receive").status_code == 400
    assert client.post("/purchases/1/reverse").status_code == 400
    assert client.post("/purchases/1/delete").status_code == 400

    token = _csrf(client, "/suppliers/new")
    xss_sup = "<script>alert('sup')</script>"
    client.post(
        "/suppliers/new",
        data={"csrf_token": token, "name": xss_sup, "contact_name": "Alex"},
    )
    client.post(
        "/products/new",
        data={
            "csrf_token": token,
            "sku": "LOW-BUY",
            "name": "Low Stock Item",
            "purchase_cost": "3.00",
            "selling_price": "9.00",
            "extra_cost_per_unit": "0.50",
            "stock_quantity": "2",
            "reorder_level": "5",
        },
    )

    # Stock Alerts "Order" link preselects the product on /purchases/
    sa_html = client.get("/stock-alerts/").get_data(as_text=True)
    assert "/purchases/?product_id=1" in sa_html
    prefill_html = client.get("/purchases/?product_id=1").get_data(as_text=True)
    assert 'value="1" data-unit-cost="3.00"' in prefill_html or 'selected' in prefill_html
    # "Stock already received" checkbox MUST be unchecked by default!
    assert re.search(r'name="receive_now"[^>]*checked', prefill_html) is None

    # Create ordered purchase
    form = {
        "csrf_token": token,
        "supplier_id": "1",
        "product_id": "1",
        "quantity": "6",
        "unit_cost": "3.00",
        "extra_cost_per_unit": "0.50",
        "reference_number": "INV-XSS-<script>",
        "purchase_date": date.today().isoformat(),
        "note": "First order",
    }
    r1 = client.post("/purchases/", data=form, follow_redirects=True)
    assert "Saved Purchase #1 as Ordered." in r1.get_data(as_text=True)
    assert xss_sup not in r1.get_data(as_text=True)
    assert "&lt;script&gt;" in r1.get_data(as_text=True)

    # Posting same supplier+product+ref+date without confirm_duplicate triggers warning!
    dup_warn = client.post("/purchases/", data=form)
    dup_html = dup_warn.get_data(as_text=True)
    assert "Possible duplicate purchase detected" in dup_html
    assert "confirm_duplicate" in dup_html

    # Confirming duplicate succeeds explicitly
    r2 = client.post(
        "/purchases/",
        data={**form, "confirm_duplicate": "1"},
        follow_redirects=True,
    )
    assert "Saved Purchase #2 as Ordered." in r2.get_data(as_text=True)

    # Double-receiving Purchase #1 adds stock ONLY ONCE
    client.post("/purchases/1/receive", data={"csrf_token": token}, follow_redirects=True)
    double_recv = client.post("/purchases/1/receive", data={"csrf_token": token}, follow_redirects=True)
    assert "already been marked" in double_recv.get_data(as_text=True)

    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        assert get_product(conn, 1)["stock_quantity"] == 8  # 2 opening + 6 received once!
        assert len(list_purchases(conn)) == 2
    finally:
        conn.close()
