"""Automated tests for Low-Stock and Out-of-Stock Alerts feature."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bizlens import create_app
from bizlens.calculations import (
    analyze_dead_stock,
    calculate_stock_alerts,
    classify_stock_status,
)
from bizlens.config import TestConfig
from bizlens.csv_io import export_products_csv, parse_and_validate_products_csv
from bizlens.db import (
    create_product,
    get_connection,
    get_default_low_stock_threshold,
    get_product,
    init_db,
    list_products_with_last_sale,
    list_sales,
    record_sale,
    set_default_low_stock_threshold,
)
from bizlens.insights import build_insights
from bizlens.validators import validate_product_form, validate_reorder_threshold

CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


@pytest.fixture()
def app(tmp_path: Path):
    db_file = tmp_path / "stock_alerts_test.db"
    return create_app(TestConfig, DATABASE_PATH=str(db_file))


@pytest.fixture()
def client(app):
    return app.test_client()


def _csrf(client, url: str = "/stock-alerts/") -> str:
    resp = client.get(url)
    assert resp.status_code == 200
    m = CSRF_RE.search(resp.get_data(as_text=True))
    assert m is not None
    return m.group(1)


def test_schema_migration_preserves_existing_products(tmp_path: Path) -> None:
    """Older DB lacking reorder_level and settings table upgrades cleanly in place."""
    db_file = tmp_path / "legacy.db"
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
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO products (
            sku, name, purchase_cost, selling_price, extra_cost_per_unit,
            stock_quantity, created_at, updated_at
        ) VALUES ('LEGACY-1', 'Legacy Item', '5.00', '12.00', '0.50', 3, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    # Running init_db must add reorder_level (NULL) and settings table without data loss
    init_db(db_file)
    conn2 = get_connection(db_file)
    try:
        prod = get_product(conn2, 1)
        assert prod is not None
        assert prod["sku"] == "LEGACY-1"
        assert prod["stock_quantity"] == 3
        assert prod["reorder_level"] is None
        assert get_default_low_stock_threshold(conn2) == 5

        set_default_low_stock_threshold(conn2, 8)
        assert get_default_low_stock_threshold(conn2) == 8
    finally:
        conn2.close()


def test_classify_stock_status_null_zero_and_custom() -> None:
    # NULL -> uses global default (5)
    assert classify_stock_status(0, None, 5) == ("out_of_stock", 5, "default")
    assert classify_stock_status(5, None, 5) == ("low_stock", 5, "default")
    assert classify_stock_status(6, None, 5) == ("healthy", 5, "default")

    # 0 -> disables low-stock alerts, keeps out-of-stock alert
    assert classify_stock_status(1, 0, 5) == ("healthy", 0, "custom")
    assert classify_stock_status(0, 0, 5) == ("out_of_stock", 0, "custom")

    # Custom positive threshold overrides global default
    assert classify_stock_status(10, 12, 5) == ("low_stock", 12, "custom")
    assert classify_stock_status(13, 12, 5) == ("healthy", 12, "custom")

    # Global default = 0 disables low-stock alerts for NULL products only
    assert classify_stock_status(2, None, 0) == ("healthy", 0, "default")
    assert classify_stock_status(0, None, 0) == ("out_of_stock", 0, "default")
    assert classify_stock_status(2, 4, 0) == ("low_stock", 4, "custom")


def test_calculate_stock_alerts_no_restock_target_fields() -> None:
    rows = [
        {
            "id": 1,
            "sku": "OOS-1",
            "name": "Zero Stock Disabled Low",
            "purchase_cost": "4.00",
            "extra_cost_per_unit": "1.00",
            "selling_price": "10.00",
            "stock_quantity": 0,
            "reorder_level": 0,
            "last_sale_date": "2026-12-20",
            "sale_count": 2,
        },
        {
            "id": 2,
            "sku": "LOW-1",
            "name": "Custom Threshold Low",
            "purchase_cost": "5.00",
            "extra_cost_per_unit": "0.00",
            "selling_price": "15.00",
            "stock_quantity": 7,
            "reorder_level": 10,
            "last_sale_date": None,
            "sale_count": 0,
        },
        {
            "id": 3,
            "sku": "OK-1",
            "name": "Healthy Stock",
            "purchase_cost": "3.00",
            "extra_cost_per_unit": "0.00",
            "selling_price": "9.00",
            "stock_quantity": 20,
            "reorder_level": None,
            "last_sale_date": "2026-12-24",
            "sale_count": 5,
        },
    ]

    report = calculate_stock_alerts(rows, default_threshold=5, dead_stock_ids={2})
    assert report.out_of_stock_count == 1
    assert report.low_stock_count == 1
    assert report.healthy_count == 1
    assert report.total_alert_count == 2
    assert [i.sku for i in report.items] == ["OOS-1", "LOW-1", "OK-1"]
    assert report.items[1].is_dead_stock is True

    # Alert trigger only — must not expose restock target or restock cost fields
    assert not hasattr(report, "estimated_restock_cost")
    assert not hasattr(report.items[0], "shortage")
    assert not hasattr(report.items[0], "estimated_restock_cost")


def test_validators_for_reorder_level_and_global_threshold() -> None:
    blank = validate_product_form(
        {
            "sku": "V-1",
            "name": "Blank Reorder",
            "purchase_cost": "1.00",
            "selling_price": "2.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "5",
            "reorder_level": "",
        }
    )
    assert blank.is_valid
    assert blank.data["reorder_level"] is None

    zero = validate_product_form(
        {
            "sku": "V-2",
            "name": "Zero Reorder",
            "purchase_cost": "1.00",
            "selling_price": "2.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "5",
            "reorder_level": "0",
        }
    )
    assert zero.is_valid
    assert zero.data["reorder_level"] == 0

    bad = validate_product_form(
        {
            "sku": "V-3",
            "name": "Bad Reorder",
            "purchase_cost": "1.00",
            "selling_price": "2.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "5",
            "reorder_level": "-2",
        }
    )
    assert not bad.is_valid
    assert "reorder_level" in bad.errors

    assert validate_reorder_threshold("0") == (0, None)
    assert validate_reorder_threshold("12") == (12, None)
    _, err_neg = validate_reorder_threshold("-1")
    assert err_neg is not None
    _, err_dec = validate_reorder_threshold("3.5")
    assert err_dec is not None


def test_csv_backward_compatibility_with_and_without_reorder_level() -> None:
    # Legacy CSV lacking reorder_level imports cleanly with reorder_level="" (-> None)
    legacy_csv = (
        "sku,name,purchase_cost,selling_price,extra_cost_per_unit,stock_quantity\n"
        "LEG-CSV-1,Old Format Item,2.00,6.00,0.50,10\n"
    ).encode("utf-8")
    parsed_legacy = parse_and_validate_products_csv(legacy_csv, set())
    assert parsed_legacy.can_import is True
    assert parsed_legacy.rows[0].cleaned["reorder_level"] == ""

    # New CSV with blank, 0, and custom values
    new_csv = (
        "sku,name,purchase_cost,selling_price,extra_cost_per_unit,stock_quantity,reorder_level\n"
        "NEW-1,Default Trigger,2.00,6.00,0.00,10,\n"
        "NEW-2,Disabled Low,2.00,6.00,0.00,10,0\n"
        "NEW-3,Custom Trigger,2.00,6.00,0.00,10,15\n"
    ).encode("utf-8")
    parsed_new = parse_and_validate_products_csv(new_csv, set())
    assert parsed_new.can_import is True
    assert [r.cleaned["reorder_level"] for r in parsed_new.rows] == ["", "0", "15"]

    # Export leaves None blank (not "None")
    exported = export_products_csv(
        [
            {
                "sku": "EXP-1",
                "name": "Default SKU",
                "purchase_cost": "1.00",
                "selling_price": "3.00",
                "extra_cost_per_unit": "0.00",
                "stock_quantity": 5,
                "reorder_level": None,
            }
        ]
    )
    assert "None" not in exported


def test_insights_respects_custom_thresholds_and_reports_out_of_stock(db_conn) -> None:
    today = date(2026, 12, 28)
    pid_oos = create_product(
        db_conn,
        sku="OOS-A",
        name="Out Active",
        purchase_cost=Decimal("2.00"),
        selling_price=Decimal("8.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=1,
        reorder_level=0,
    )
    record_sale(
        db_conn,
        product_id=pid_oos,
        quantity=1,
        actual_selling_price=Decimal("8.00"),
        sale_date=today,
    )

    pid_low = create_product(
        db_conn,
        sku="LOW-C",
        name="Custom Low",
        purchase_cost=Decimal("2.00"),
        selling_price=Decimal("8.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=9,
        reorder_level=10,
    )
    record_sale(
        db_conn,
        product_id=pid_low,
        quantity=1,
        actual_selling_price=Decimal("8.00"),
        sale_date=today,
    )

    pid_off = create_product(
        db_conn,
        sku="OFF-L",
        name="Low Alert Disabled",
        purchase_cost=Decimal("2.00"),
        selling_price=Decimal("8.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=2,
        reorder_level=0,
    )
    record_sale(
        db_conn,
        product_id=pid_off,
        quantity=1,
        actual_selling_price=Decimal("8.00"),
        sale_date=today,
    )

    products = list_products_with_last_sale(db_conn)
    sales = list_sales(db_conn)
    dead_report = analyze_dead_stock(products, threshold_days=90, as_of=today)
    alerts = build_insights(products, sales, dead_report, default_low_stock_threshold=5)

    by_cat = {a.category: a for a in alerts}
    assert "out_of_stock" in by_cat
    assert by_cat["out_of_stock"].severity == "critical"
    assert "OOS-A" in by_cat["out_of_stock"].evidence[0]["Record"]

    assert "low_stock" in by_cat
    low_records = " ".join(e["Record"] for e in by_cat["low_stock"].evidence)
    assert "LOW-C" in low_records
    assert "OFF-L" not in low_records


def test_stock_alerts_routes_csrf_filters_dashboard_and_xss(app, client) -> None:
    # Empty state & strict CSP headers
    empty_resp = client.get("/stock-alerts/")
    assert empty_resp.status_code == 200
    empty_html = empty_resp.get_data(as_text=True)
    assert "No products in catalog yet" in empty_html
    assert "default-src 'self'" in empty_resp.headers.get("Content-Security-Policy", "")
    assert "style-src 'self'" in empty_resp.headers.get("Content-Security-Policy", "")
    assert "https://" not in empty_html
    assert "http://" not in empty_html
    assert 'style="' not in empty_html.lower()
    assert "restock cost" not in empty_html.lower()

    # CSRF blocks threshold update without token
    assert client.post("/stock-alerts/settings", data={"default_threshold": "10"}).status_code == 400

    # Seed products directly
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        pid1 = create_product(
            conn,
            sku="SA-OOS",
            name="<script>alert('sa')</script>",
            purchase_cost=Decimal("5.00"),
            selling_price=Decimal("12.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=0,
            reorder_level=0,
        )
        create_product(
            conn,
            sku="SA-LOW",
            name="Active Low Item",
            purchase_cost=Decimal("3.00"),
            selling_price=Decimal("10.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=6,
            reorder_level=None,
        )
        record_sale(
            conn,
            product_id=pid1,
            quantity=1,
            actual_selling_price=Decimal("12.00"),
            sale_date=date.today(),
            decrement_stock=False,
        )
        create_product(
            conn,
            sku="SA-OK",
            name="Well Stocked",
            purchase_cost=Decimal("3.00"),
            selling_price=Decimal("10.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=25,
            reorder_level=None,
        )
    finally:
        conn.close()

    # Default threshold is 5 -> SA-LOW (6) is healthy, SA-OOS (0) is out_of_stock
    before = client.get("/stock-alerts/").get_data(as_text=True)
    assert "SA-OOS" in before
    assert "SA-LOW" not in before
    assert "<script>alert('sa')</script>" not in before
    assert "&lt;script&gt;" in before

    # Update global default threshold to 8 -> SA-LOW becomes low_stock!
    token = _csrf(client)
    updated = client.post(
        "/stock-alerts/settings",
        data={"csrf_token": token, "default_threshold": "8"},
        follow_redirects=True,
    )
    assert updated.status_code == 200
    after_html = updated.get_data(as_text=True)
    assert "SA-OOS" in after_html
    assert "SA-LOW" in after_html
    assert "SA-OK" not in after_html

    # Filters: out_of_stock, low_stock, search, activity
    oos_only = client.get("/stock-alerts/?status=out_of_stock").get_data(as_text=True)
    assert "SA-OOS" in oos_only and "SA-LOW" not in oos_only

    low_only = client.get("/stock-alerts/?status=low_stock").get_data(as_text=True)
    assert "SA-LOW" in low_only and "SA-OOS" not in low_only

    dead_only = client.get("/stock-alerts/?status=alerts&activity=dead_only").get_data(as_text=True)
    assert "SA-LOW" in dead_only and "SA-OOS" not in dead_only

    # Dashboard summary shows Stock Alert counts and NO restock cost
    dash_html = client.get("/").get_data(as_text=True)
    assert "Stock Alert:" in dash_html
    assert "1 out of stock, 1 low stock" in dash_html
    assert "restock cost" not in dash_html.lower()
