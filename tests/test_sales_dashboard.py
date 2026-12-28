"""Automated tests for BizLens Sales Dashboard analytics, filters, chart, and routes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bizlens import create_app
from bizlens.calculations import calculate_sales_dashboard
from bizlens.charts import build_monthly_chart
from bizlens.config import TestConfig
from bizlens.db import create_product, get_connection, list_sales, record_sale
from bizlens.demo_data import load_demo_data


@pytest.fixture()
def app(tmp_path: Path):
    db_file = tmp_path / "sales_dash_test.db"
    return create_app(TestConfig, DATABASE_PATH=str(db_file))


@pytest.fixture()
def client(app):
    return app.test_client()


def test_sales_dashboard_empty_calculations_and_chart() -> None:
    empty = calculate_sales_dashboard([])
    assert empty.total_revenue == Decimal("0.00")
    assert empty.total_cogs == Decimal("0.00")
    assert empty.total_profit == Decimal("0.00")
    assert empty.gross_margin_pct is None
    assert empty.total_orders == 0
    assert empty.total_units_sold == 0
    assert empty.average_order_value is None
    assert empty.loss_order_count == 0
    assert empty.top_products == []
    assert empty.monthly_trend == []
    assert build_monthly_chart([]) is None


def test_sales_dashboard_top_5_ranking_zero_price_and_month_gap_fill() -> None:
    sales = [
        # 7 distinct SKUs across Aug, Sep, and Dec (Oct & Nov should be zero-filled)
        {
            "product_sku": "P1",
            "product_name": "Product 1",
            "quantity": 10,
            "actual_selling_price": "20.00",
            "unit_purchase_cost": "8.00",
            "unit_extra_cost": "2.00",
            "sale_date": "2026-08-10",
        },
        {
            "product_sku": "P2",
            "product_name": "Product 2",
            "quantity": 5,
            "actual_selling_price": "30.00",
            "unit_purchase_cost": "10.00",
            "unit_extra_cost": "0.00",
            "sale_date": "2026-08-15",
        },
        {
            "product_sku": "P3",
            "product_name": "Product 3",
            "quantity": 4,
            "actual_selling_price": "25.00",
            "unit_purchase_cost": "15.00",
            "unit_extra_cost": "0.00",
            "sale_date": "2026-09-01",
        },
        {
            "product_sku": "P4",
            "product_name": "Product 4",
            "quantity": 3,
            "actual_selling_price": "20.00",
            "unit_purchase_cost": "10.00",
            "unit_extra_cost": "0.00",
            "sale_date": "2026-09-20",
        },
        {
            "product_sku": "P5",
            "product_name": "Product 5",
            "quantity": 2,
            "actual_selling_price": "15.00",
            "unit_purchase_cost": "20.00",  # Loss order (-$10)
            "unit_extra_cost": "0.00",
            "sale_date": "2026-12-02",
        },
        {
            "product_sku": "P6",
            "product_name": "Product 6",
            "quantity": 1,
            "actual_selling_price": "10.00",
            "unit_purchase_cost": "5.00",
            "unit_extra_cost": "0.00",
            "sale_date": "2026-12-05",
        },
        {
            "product_sku": "P7",
            "product_name": "Zero Price Sample",
            "quantity": 4,
            "actual_selling_price": "0.00",  # Loss giveaway (-$4)
            "unit_purchase_cost": "1.00",
            "unit_extra_cost": "0.00",
            "sale_date": "2026-12-10",
        },
    ]

    metrics = calculate_sales_dashboard(sales, top_n=5)
    assert metrics.total_revenue == Decimal("550.00")  # 200+150+100+60+30+10+0
    assert metrics.total_cogs == Decimal("289.00")  # 100+50+60+30+40+5+4
    assert metrics.total_profit == Decimal("261.00")
    assert metrics.total_orders == 7
    assert metrics.total_units_sold == 29
    assert metrics.loss_order_count == 2
    assert [p.sku for p in metrics.top_products] == ["P1", "P2", "P3", "P4", "P5"]

    months = [m.month for m in metrics.monthly_trend]
    assert months == ["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
    assert metrics.monthly_trend[2].revenue == Decimal("0.00")
    assert metrics.monthly_trend[2].margin_pct is None
    assert metrics.monthly_trend[4].gross_profit == Decimal("-9.00")  # (30+10+0) - (40+5+4)

    chart = build_monthly_chart(metrics.monthly_trend)
    assert chart is not None
    assert len(chart.bars) == 10  # 5 months x 2 bars
    loss_bars = [b for b in chart.bars if b.css_class == "chart-bar-loss"]
    assert len(loss_bars) == 1
    assert loss_bars[0].y == chart.zero_y


def test_sales_dashboard_skips_gap_fill_for_huge_span() -> None:
    sales = [
        {
            "product_sku": "OLD",
            "product_name": "Old Item",
            "quantity": 1,
            "actual_selling_price": "10.00",
            "unit_purchase_cost": "5.00",
            "unit_extra_cost": "0.00",
            "sale_date": "2020-01-10",
        },
        {
            "product_sku": "NEW",
            "product_name": "New Item",
            "quantity": 1,
            "actual_selling_price": "20.00",
            "unit_purchase_cost": "5.00",
            "unit_extra_cost": "0.00",
            "sale_date": "2026-12-10",
        },
    ]
    metrics = calculate_sales_dashboard(sales)
    assert [m.month for m in metrics.monthly_trend] == ["2020-01", "2026-12"]


def test_list_sales_date_range_filters(db_conn) -> None:
    pid = create_product(
        db_conn,
        sku="FLT-1",
        name="Filter Item",
        purchase_cost=Decimal("5.00"),
        selling_price=Decimal("10.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=50,
    )
    record_sale(db_conn, product_id=pid, quantity=1, actual_selling_price=Decimal("10.00"), sale_date=date(2026, 10, 1))
    record_sale(db_conn, product_id=pid, quantity=2, actual_selling_price=Decimal("10.00"), sale_date=date(2026, 11, 15))
    record_sale(db_conn, product_id=pid, quantity=3, actual_selling_price=Decimal("10.00"), sale_date=date(2026, 12, 20))

    assert len(list_sales(db_conn)) == 3
    assert len(list_sales(db_conn, start_date=date(2026, 11, 1))) == 2
    assert len(list_sales(db_conn, end_date=date(2026, 11, 15))) == 2
    ranged = list_sales(db_conn, start_date=date(2026, 11, 1), end_date=date(2026, 11, 30))
    assert len(ranged) == 1
    assert ranged[0]["sale_date"] == "2026-11-15"
    assert list_sales(db_conn, start_date=date(2026, 12, 21)) == []


def test_sales_dashboard_route_empty_csp_and_no_external_urls(client) -> None:
    resp = client.get("/sales/dashboard")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    assert "No sales recorded yet" in html
    assert "Record First Sale" in html
    assert "default-src 'self'" in resp.headers.get("Content-Security-Policy", "")
    assert "style-src 'self'" in resp.headers.get("Content-Security-Policy", "")
    assert "https://" not in html
    assert "http://" not in html
    assert 'style="' not in html.lower()
    assert "onclick=" not in html.lower()


def test_sales_dashboard_route_with_demo_data_filters_and_errors(app, client) -> None:
    today = date(2026, 12, 28)
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        load_demo_data(conn, today=today)
    finally:
        conn.close()

    # Full demo dataset
    resp = client.get("/sales/dashboard")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Total Revenue" in html
    assert "Total Profit" in html
    assert "Total Orders" in html
    assert "Top 5 Selling Products" in html
    assert "Monthly Sales Trend" in html
    assert "<svg" in html
    assert "RoastCraft House Beans" in html
    assert "$1,573.90" in html

    # Filter to December only (excludes Aug/Sep stale sales)
    dec = client.get("/sales/dashboard?start=2026-12-01&end=2026-12-31")
    assert dec.status_code == 200
    dec_html = dec.get_data(as_text=True)
    assert "Dec 2026" in dec_html
    assert "Aug 2026" not in dec_html

    # Range with zero matching sales
    none_resp = client.get("/sales/dashboard?start=2025-01-01&end=2025-01-31")
    assert none_resp.status_code == 200
    assert "No sales match this date range" in none_resp.get_data(as_text=True)

    # Invalid date format
    bad_fmt = client.get("/sales/dashboard?start=2026-99-99")
    assert bad_fmt.status_code == 200
    assert "Invalid date filter:" in bad_fmt.get_data(as_text=True)

    # Inverted date range (start > end)
    inverted = client.get("/sales/dashboard?start=2026-12-31&end=2026-12-01")
    assert inverted.status_code == 200
    assert "Start date cannot be after end date." in inverted.get_data(as_text=True)


def test_sales_dashboard_escapes_xss_in_product_name(app, client) -> None:
    payload = "<script>alert('sales')</script>"
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        pid = create_product(
            conn,
            sku="XSS-S1",
            name=payload,
            purchase_cost=Decimal("2.00"),
            selling_price=Decimal("10.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=5,
        )
        record_sale(
            conn,
            product_id=pid,
            quantity=1,
            actual_selling_price=Decimal("10.00"),
            sale_date=date(2026, 12, 15),
        )
    finally:
        conn.close()

    html = client.get("/sales/dashboard").get_data(as_text=True)
    assert payload not in html
    assert "&lt;script&gt;" in html
