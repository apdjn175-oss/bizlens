"""Automated tests for BizLens Profit & Margin Analytics."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bizlens import create_app
from bizlens.calculations import calculate_profit_margin_analytics
from bizlens.config import TestConfig
from bizlens.db import (
    create_product,
    get_connection,
    list_sales,
    record_sale,
    update_product,
)


@pytest.fixture()
def app(tmp_path: Path):
    db_file = tmp_path / "profit_test.db"
    return create_app(TestConfig, DATABASE_PATH=str(db_file))


@pytest.fixture()
def client(app):
    return app.test_client()


def test_profit_analytics_empty() -> None:
    report = calculate_profit_margin_analytics([])
    assert report.total_orders == 0
    assert report.total_revenue == Decimal("0.00")
    assert report.total_cogs == Decimal("0.00")
    assert report.total_gross_profit == Decimal("0.00")
    assert report.gross_margin_pct is None
    assert report.excluded_orders == 0
    assert report.is_partial is False
    assert report.product_breakdown == []
    assert report.unknown_cost_sales == []


def test_profit_analytics_handles_unknown_zero_cost_and_zero_revenue() -> None:
    sales = [
        # Normal profitable sale: rev=100, cogs=60, profit=40
        {
            "id": 1,
            "sale_date": "2026-12-05",
            "product_sku": "A-1",
            "product_name": "Alpha",
            "quantity": 4,
            "actual_selling_price": "25.00",
            "unit_purchase_cost": "13.00",
            "unit_extra_cost": "2.00",
        },
        # Legacy sale with missing saved purchase cost: rev=50, EXCLUDED from profit & margin!
        {
            "id": 2,
            "sale_date": "2026-12-06",
            "product_sku": "A-1",
            "product_name": "Alpha",
            "quantity": 2,
            "actual_selling_price": "25.00",
            "unit_purchase_cost": "",
            "unit_extra_cost": "1.00",
        },
        # Explicit zero cost sale: rev=20, cogs=0, profit=20, margin=100%
        {
            "id": 3,
            "sale_date": "2026-12-07",
            "product_sku": "Z-1",
            "product_name": "Zero Cost Digital Guide",
            "quantity": 2,
            "actual_selling_price": "10.00",
            "unit_purchase_cost": "0.00",
            "unit_extra_cost": "0.00",
        },
        # Zero-revenue promo giveaway: rev=0, cogs=8, profit=-8, margin=None (no ZeroDivisionError)
        {
            "id": 4,
            "sale_date": "2026-12-08",
            "product_sku": "G-1",
            "product_name": "Sample Giveaway",
            "quantity": 2,
            "actual_selling_price": "0.00",
            "unit_purchase_cost": "3.50",
            "unit_extra_cost": "0.50",
        },
        # Product with ONLY unknown cost sales (invalid text) -> margin must be None, NOT 100%!
        {
            "id": 5,
            "sale_date": "2026-12-09",
            "product_sku": "U-1",
            "product_name": "All Unknown Cost",
            "quantity": 1,
            "actual_selling_price": "30.00",
            "unit_purchase_cost": "10.00",
            "unit_extra_cost": "N/A",
        },
    ]

    report = calculate_profit_margin_analytics(sales)
    assert report.total_orders == 5
    assert report.total_units_sold == 11
    assert report.total_revenue == Decimal("200.00")  # 100+50+20+0+30
    assert report.known_cost_orders == 3
    assert report.known_cost_revenue == Decimal("120.00")  # 100+20+0
    assert report.total_cogs == Decimal("68.00")  # 60+0+8
    assert report.total_gross_profit == Decimal("52.00")  # 120-68 (NOT 200-68!)
    assert report.gross_margin_pct == Decimal("43.33")  # 52/120 * 100
    assert report.excluded_orders == 2
    assert report.excluded_units == 3
    assert report.excluded_revenue == Decimal("80.00")  # 50+30
    assert report.zero_cost_orders == 1
    assert report.zero_revenue_orders == 1
    assert report.loss_orders == 1
    assert report.is_partial is True

    by_sku = {p.sku: p for p in report.product_breakdown}
    # A-1: total rev 150, known rev 100, cogs 60, profit 40, margin 40% (1 excluded)
    assert by_sku["A-1"].revenue == Decimal("150.00")
    assert by_sku["A-1"].gross_profit == Decimal("40.00")
    assert by_sku["A-1"].gross_margin_pct == Decimal("40.00")
    assert by_sku["A-1"].unknown_cost_orders == 1
    # Z-1: explicit zero cost -> 100% margin
    assert by_sku["Z-1"].cogs == Decimal("0.00")
    assert by_sku["Z-1"].gross_margin_pct == Decimal("100.00")
    assert by_sku["Z-1"].zero_cost_orders == 1
    # G-1: zero revenue -> None margin, negative profit
    assert by_sku["G-1"].gross_profit == Decimal("-8.00")
    assert by_sku["G-1"].gross_margin_pct is None
    assert by_sku["G-1"].zero_revenue_orders == 1
    # U-1: only unknown cost -> excluded, None margin
    assert by_sku["U-1"].known_cost_orders == 0
    assert by_sku["U-1"].gross_margin_pct is None


def test_changing_product_current_cost_leaves_historical_profit_unchanged(db_conn) -> None:
    pid = create_product(
        db_conn,
        sku="HIST-1",
        name="Beans 500g",
        purchase_cost=Decimal("6.00"),
        selling_price=Decimal("20.00"),
        extra_cost_per_unit=Decimal("1.00"),
        stock_quantity=10,
    )
    record_sale(
        db_conn,
        product_id=pid,
        quantity=3,
        actual_selling_price=Decimal("20.00"),
        sale_date=date(2026, 12, 10),
    )

    before = calculate_profit_margin_analytics(list_sales(db_conn))
    assert before.total_revenue == Decimal("60.00")
    assert before.total_cogs == Decimal("21.00")
    assert before.total_gross_profit == Decimal("39.00")
    assert before.gross_margin_pct == Decimal("65.00")

    # Dramatically change product's current cost AFTER the sale
    update_product(
        db_conn,
        pid,
        sku="HIST-1",
        name="Beans 500g",
        purchase_cost=Decimal("99.00"),
        selling_price=Decimal("120.00"),
        extra_cost_per_unit=Decimal("50.00"),
        stock_quantity=7,
    )

    after = calculate_profit_margin_analytics(list_sales(db_conn))
    assert after.total_revenue == Decimal("60.00")
    assert after.total_cogs == Decimal("21.00")
    assert after.total_gross_profit == Decimal("39.00")
    assert after.gross_margin_pct == Decimal("65.00")


def test_profit_analytics_route_filters_missing_cost_xss_and_csp(app, client) -> None:
    # Empty state & strict CSP headers
    empty = client.get("/profit-analytics/")
    assert empty.status_code == 200
    empty_html = empty.get_data(as_text=True)
    assert "No sales recorded yet" in empty_html
    assert "default-src 'self'" in empty.headers.get("Content-Security-Policy", "")
    assert "style-src 'self'" in empty.headers.get("Content-Security-Policy", "")
    assert "https://" not in empty_html and "http://" not in empty_html
    assert 'style="' not in empty_html.lower()

    xss_name = "<script>alert('pm')</script>"
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        p1 = create_product(
            conn,
            sku="PM-1",
            name=xss_name,
            purchase_cost=Decimal("10.00"),
            selling_price=Decimal("25.00"),
            extra_cost_per_unit=Decimal("2.00"),
            stock_quantity=20,
        )
        record_sale(
            conn,
            product_id=p1,
            quantity=2,
            actual_selling_price=Decimal("25.00"),
            sale_date=date(2026, 12, 15),
        )
        record_sale(
            conn,
            product_id=p1,
            quantity=1,
            actual_selling_price=Decimal("0.00"),
            sale_date=date(2026, 12, 16),
        )
        # Legacy sale row with blank saved cost
        conn.execute(
            """
            INSERT INTO sales (
                product_id, product_sku, product_name, quantity,
                actual_selling_price, unit_purchase_cost, unit_extra_cost,
                sale_date, created_at
            ) VALUES (NULL, 'LEG-S', 'Legacy Unknown Sale', 1, '40.00', '', '0.00', '2026-11-10', '2026-11-10T10:00:00Z')
            """
        )
        conn.commit()
    finally:
        conn.close()

    resp = client.get("/profit-analytics/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Partial profit calculation:" in html
    assert "1 sale(s)" in html
    assert "$90.00" in html  # total revenue 50+0+40
    assert "$14.00" in html  # known profit: (50-24) + (0-12) = 14
    assert "LEG-S" in html
    assert xss_name not in html
    assert "&lt;script&gt;" in html

    # Date filter to December excludes November legacy unknown-cost sale!
    dec = client.get("/profit-analytics/?start=2026-12-01&end=2026-12-31").get_data(as_text=True)
    assert "Partial profit calculation:" not in dec
    assert "$50.00" in dec
    assert "LEG-S" not in dec

    # Inverted date filter
    bad = client.get("/profit-analytics/?start=2026-12-31&end=2026-12-01").get_data(as_text=True)
    assert "Start date cannot be after end date." in bad

    # No matching sales
    none = client.get("/profit-analytics/?start=2025-01-01&end=2025-01-31").get_data(as_text=True)
    assert "No sales match this date range" in none

    # View filters
    zr = client.get("/profit-analytics/?view=zero_revenue").get_data(as_text=True)
    assert "PM-1" in zr and "LEG-S" not in zr
    uk = client.get("/profit-analytics/?view=unknown_cost").get_data(as_text=True)
    assert "LEG-S" in uk
