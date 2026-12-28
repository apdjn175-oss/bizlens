"""Tests for persisted display currency selector (symbol switch only)."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

from bizlens import create_app
from bizlens.calculations import MonthlySalesPoint, format_money
from bizlens.charts import build_monthly_chart
from bizlens.config import SUPPORTED_CURRENCIES, TestConfig
from bizlens.db import get_connection, get_currency_code, set_currency_code
from bizlens.demo_data import load_demo_data


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, "Expected csrf_token hidden input in HTML"
    return match.group(1)


def _make_app(db_path: Path, **overrides):
    return create_app(TestConfig, DATABASE_PATH=str(db_path), **overrides)


def test_supported_currency_labels_and_negative_formatting():
    assert set(SUPPORTED_CURRENCIES.keys()) == {
        "INR",
        "USD",
        "EUR",
        "GBP",
        "AED",
        "JPY",
        "CAD",
        "AUD",
        "SGD",
    }
    assert SUPPORTED_CURRENCIES["AED"]["option_label"] == "AED (UAE Dirham)"
    assert "AED (AED)" not in SUPPORTED_CURRENCIES["AED"]["option_label"]
    assert SUPPORTED_CURRENCIES["AED"]["symbol"] == "AED "

    assert format_money(Decimal("1234.50"), SUPPORTED_CURRENCIES["INR"]["symbol"]) == "₹1,234.50"
    assert format_money(Decimal("-45.00"), SUPPORTED_CURRENCIES["INR"]["symbol"]) == "-₹45.00"
    assert format_money(Decimal("1234.50"), SUPPORTED_CURRENCIES["AED"]["symbol"]) == "AED 1,234.50"
    assert format_money(Decimal("-45.00"), SUPPORTED_CURRENCIES["AED"]["symbol"]) == "-AED 45.00"
    assert format_money(Decimal("-12.30"), SUPPORTED_CURRENCIES["CAD"]["symbol"]) == "-CA$12.30"
    assert format_money(Decimal("1000"), SUPPORTED_CURRENCIES["JPY"]["symbol"]) == "¥1,000.00"


def test_chart_plot_left_accommodates_wide_currency_prefixes():
    points = [
        MonthlySalesPoint(
            month="2026-12",
            label="Dec 2026",
            order_count=2,
            units_sold=10,
            revenue=Decimal("1000.00"),
            total_cost=Decimal("600.00"),
            gross_profit=Decimal("400.00"),
            margin_pct=Decimal("40.00"),
        )
    ]
    chart = build_monthly_chart(points, currency_symbol=SUPPORTED_CURRENCIES["AED"]["symbol"])
    assert chart is not None
    assert chart.plot_left >= 96
    assert any(g.label.startswith("AED ") for g in chart.gridlines)
    assert any("AED 1,000.00" in b.tooltip for b in chart.bars)


def test_currency_defaults_to_usd_and_persists_in_settings(tmp_path: Path):
    db_path = tmp_path / "currency_persist.db"
    app = _make_app(db_path)
    conn = get_connection(str(db_path))
    try:
        load_demo_data(conn)
        assert get_currency_code(conn) is None
    finally:
        conn.close()

    client = app.test_client()
    dash_html = client.get("/").get_data(as_text=True)
    assert "AED (UAE Dirham)" in dash_html
    assert "AED (AED)" not in dash_html
    assert "$" in dash_html
    csrf = _extract_csrf(dash_html)

    # Switch to INR
    resp = client.post(
        "/settings/currency",
        data={"csrf_token": csrf, "currency_code": "INR", "next": "/insights/"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/insights/")

    # Confirm persisted in a fresh app instance (no schema migration, no external state)
    fresh_app = _make_app(db_path)
    fresh_client = fresh_app.test_client()

    dash_inr = fresh_client.get("/").get_data(as_text=True)
    assert "₹" in dash_inr
    assert 'value="INR" selected' in dash_inr

    insights_inr = fresh_client.get("/insights/").get_data(as_text=True)
    assert "₹" in insights_inr

    sales_dash_inr = fresh_client.get("/sales/dashboard").get_data(as_text=True)
    assert "₹" in sales_dash_inr

    product_form_inr = fresh_client.get("/products/new").get_data(as_text=True)
    assert "Purchase Cost (₹)" in product_form_inr

    sim_inr = fresh_client.get("/simulator/").get_data(as_text=True)
    assert "Fixed Amount (₹)" in sim_inr


def test_currency_env_fallback_when_setting_unset(tmp_path: Path):
    db_path = tmp_path / "currency_env.db"
    app = _make_app(db_path, CURRENCY_SYMBOL="£")
    client = app.test_client()
    html = client.get("/products/new").get_data(as_text=True)
    assert "Purchase Cost (£)" in html
    assert 'value="GBP" selected' in html


def test_currency_switch_preserves_stored_amounts_and_plain_csv(tmp_path: Path):
    db_path = tmp_path / "currency_amounts.db"
    app = _make_app(db_path)
    conn = get_connection(str(db_path))
    try:
        load_demo_data(conn)
        before_products = [
            dict(r) for r in conn.execute("SELECT sku, purchase_cost, selling_price, extra_cost_per_unit FROM products ORDER BY id")
        ]
        before_sales = [
            dict(r) for r in conn.execute("SELECT id, actual_selling_price, unit_purchase_cost, unit_extra_cost FROM sales ORDER BY id")
        ]
        set_currency_code(conn, "AED")
        after_products = [
            dict(r) for r in conn.execute("SELECT sku, purchase_cost, selling_price, extra_cost_per_unit FROM products ORDER BY id")
        ]
        after_sales = [
            dict(r) for r in conn.execute("SELECT id, actual_selling_price, unit_purchase_cost, unit_extra_cost FROM sales ORDER BY id")
        ]
    finally:
        conn.close()

    assert after_products == before_products
    assert after_sales == before_sales

    client = app.test_client()
    dash_aed = client.get("/").get_data(as_text=True)
    assert "AED " in dash_aed

    product_form_aed = client.get("/products/new").get_data(as_text=True)
    assert "Purchase Cost (AED)" in product_form_aed
    assert "Purchase Cost (AED )" not in product_form_aed

    csv_resp = client.get("/products/export")
    assert csv_resp.status_code == 200
    csv_text = csv_resp.get_data(as_text=True)
    assert "AED" not in csv_text
    assert "₹" not in csv_text
    assert "$" not in csv_text


def test_currency_csrf_invalid_code_and_open_redirect_protection(tmp_path: Path):
    db_path = tmp_path / "currency_security.db"
    app = _make_app(db_path)
    client = app.test_client()

    # Missing CSRF rejected
    no_csrf = client.post("/settings/currency", data={"currency_code": "INR"})
    assert no_csrf.status_code == 400

    html = client.get("/").get_data(as_text=True)
    csrf = _extract_csrf(html)

    # Unsupported currency code rejected without persisting
    bad_code = client.post(
        "/settings/currency",
        data={"csrf_token": csrf, "currency_code": "BTC", "next": "/products/"},
        follow_redirects=False,
    )
    assert bad_code.status_code == 302
    assert bad_code.headers["Location"].endswith("/products/")

    conn = get_connection(str(db_path))
    try:
        assert get_currency_code(conn) is None
    finally:
        conn.close()

    # Open redirect attempts fall back to "/"
    for unsafe_next in (
        "https://evil.example/steal",
        "//evil.example/steal",
        "/\\evil.example/steal",
        "products/",
        "/products\\evil",
    ):
        resp = client.post(
            "/settings/currency",
            data={"csrf_token": csrf, "currency_code": "EUR", "next": unsafe_next},
            follow_redirects=False,
        )
        assert resp.status_code == 302
        location = resp.headers["Location"]
        assert location == "/" or location.endswith("://localhost/")
        assert "evil" not in location
