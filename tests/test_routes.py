"""End-to-end HTTP route, CSRF, XSS, and security header tests for BizLens."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from bizlens import create_app
from bizlens.config import TestConfig
from bizlens.db import get_connection
from bizlens.demo_data import load_demo_data

CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


@pytest.fixture()
def app(tmp_path: Path):
    db_file = tmp_path / "routes_test.db"
    application = create_app(TestConfig, DATABASE_PATH=str(db_file))
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


def _get_csrf(client, url: str = "/products/new") -> str:
    resp = client.get(url)
    assert resp.status_code == 200
    match = CSRF_RE.search(resp.get_data(as_text=True))
    assert match is not None, f"CSRF token not found on {url}"
    return match.group(1)


def test_empty_states_security_headers_and_no_external_urls(client) -> None:
    pages = ["/", "/products/", "/sales/", "/simulator/", "/dead-stock/", "/insights/"]
    for url in pages:
        resp = client.get(url)
        assert resp.status_code == 200, f"Unexpected status on {url}"
        html = resp.get_data(as_text=True)

        # Security headers
        assert "default-src 'self'" in resp.headers.get("Content-Security-Policy", "")
        assert "script-src 'self'" in resp.headers.get("Content-Security-Policy", "")
        assert "style-src 'self'" in resp.headers.get("Content-Security-Policy", "")
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"
        assert resp.headers.get("X-Frame-Options") == "DENY"
        assert resp.headers.get("Referrer-Policy") == "no-referrer"

        # No external requests, fonts, CDNs, or inline style/script handlers
        assert "https://" not in html
        assert "http://" not in html
        assert "onclick=" not in html.lower()
        assert 'style="' not in html.lower()


def test_csrf_protection_blocks_missing_and_invalid_tokens(client) -> None:
    # Missing CSRF token
    resp = client.post(
        "/products/new",
        data={
            "sku": "NO-CSRF",
            "name": "Blocked Item",
            "purchase_cost": "1.00",
            "selling_price": "2.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "5",
        },
    )
    assert resp.status_code == 400
    assert "CSRF" in resp.get_data(as_text=True)

    # Wrong CSRF token
    _get_csrf(client, "/products/new")
    resp_bad = client.post(
        "/products/new",
        data={
            "csrf_token": "tampered-invalid-token",
            "sku": "BAD-CSRF",
            "name": "Blocked Item",
            "purchase_cost": "1.00",
            "selling_price": "2.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "5",
        },
    )
    assert resp_bad.status_code == 400


def test_product_crud_validation_and_duplicate_sku(client) -> None:
    token = _get_csrf(client, "/products/new")

    # Invalid price rejected server-side
    bad = client.post(
        "/products/new",
        data={
            "csrf_token": token,
            "sku": "WIDGET-1",
            "name": "Test Widget",
            "purchase_cost": "-5.00",
            "selling_price": "12.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "10",
        },
    )
    assert bad.status_code == 200
    assert "Purchase cost cannot be negative." in bad.get_data(as_text=True)

    # Valid create
    created = client.post(
        "/products/new",
        data={
            "csrf_token": token,
            "sku": "widget-1",
            "name": "Test Widget",
            "purchase_cost": "5.00",
            "selling_price": "15.00",
            "extra_cost_per_unit": "1.00",
            "stock_quantity": "10",
        },
        follow_redirects=True,
    )
    assert created.status_code == 200
    body = created.get_data(as_text=True)
    assert "WIDGET-1" in body
    assert "$6.00" in body  # landed cost
    assert "$9.00" in body  # unit profit

    # Duplicate SKU rejected
    dup = client.post(
        "/products/new",
        data={
            "csrf_token": token,
            "sku": "WIDGET-1",
            "name": "Duplicate Widget",
            "purchase_cost": "1.00",
            "selling_price": "2.00",
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "1",
        },
    )
    assert dup.status_code == 200
    assert "already exists" in dup.get_data(as_text=True)

    # Edit product
    edited = client.post(
        "/products/1/edit",
        data={
            "csrf_token": token,
            "sku": "WIDGET-1",
            "name": "Updated Widget",
            "purchase_cost": "5.00",
            "selling_price": "20.00",
            "extra_cost_per_unit": "1.00",
            "stock_quantity": "12",
            "expected_stock": "10",
            "adjustment_reason": "Stock count",
        },
        follow_redirects=True,
    )
    assert "Updated Widget" in edited.get_data(as_text=True)

    # Delete product
    deleted = client.post(
        "/products/1/delete",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    assert deleted.status_code == 200
    assert "No products yet" in deleted.get_data(as_text=True)


def test_sales_flow_oversell_zero_price_and_undo(client) -> None:
    token = _get_csrf(client, "/products/new")
    client.post(
        "/products/new",
        data={
            "csrf_token": token,
            "sku": "JAR-01",
            "name": "Spice Jar",
            "purchase_cost": "4.00",
            "selling_price": "10.00",
            "extra_cost_per_unit": "1.00",
            "stock_quantity": "5",
        },
    )

    # Reject overselling
    oversell = client.post(
        "/sales/",
        data={
            "csrf_token": token,
            "product_id": "1",
            "quantity": "6",
            "actual_selling_price": "10.00",
            "sale_date": date.today().isoformat(),
        },
    )
    assert oversell.status_code == 200
    assert "Only 5 unit(s) of JAR-01 are in stock" in oversell.get_data(as_text=True)

    # Zero-price promotional giveaway succeeds with N/A margin and negative profit
    giveaway = client.post(
        "/sales/",
        data={
            "csrf_token": token,
            "product_id": "1",
            "quantity": "2",
            "actual_selling_price": "0.00",
            "sale_date": date.today().isoformat(),
        },
        follow_redirects=True,
    )
    assert giveaway.status_code == 200
    html = giveaway.get_data(as_text=True)
    assert "-$10.00" in html
    assert "N/A" in html
    assert "(3 in stock)" in html

    # Undo restores stock back to 5
    undone = client.post("/sales/1/delete", data={"csrf_token": token}, follow_redirects=True)
    assert undone.status_code == 200
    assert "(5 in stock)" in undone.get_data(as_text=True)


def test_discount_simulator_flags_loss_and_validates(client) -> None:
    token = _get_csrf(client, "/simulator/")

    loss_resp = client.post(
        "/simulator/",
        data={
            "csrf_token": token,
            "purchase_cost": "18.00",
            "extra_cost_per_unit": "2.00",
            "selling_price": "25.00",
            "discount_type": "percent",
            "discount_value": "30",
            "quantity": "4",
        },
    )
    assert loss_resp.status_code == 200
    html = loss_resp.get_data(as_text=True)
    assert "Loss-Making Price" in html
    assert "$17.50" in html
    assert "-$10.00" in html

    invalid_resp = client.post(
        "/simulator/",
        data={
            "csrf_token": token,
            "purchase_cost": "10.00",
            "extra_cost_per_unit": "0.00",
            "selling_price": "20.00",
            "discount_type": "percent",
            "discount_value": "150",
            "quantity": "1",
        },
    )
    assert invalid_resp.status_code == 200
    assert "between 0 and 100" in invalid_resp.get_data(as_text=True)


def test_xss_escaping_across_pages(client) -> None:
    token = _get_csrf(client, "/products/new")
    payload = "<script>alert('xss')</script>"
    client.post(
        "/products/new",
        data={
            "csrf_token": token,
            "sku": "XSS-1",
            "name": payload,
            "purchase_cost": "10.00",
            "selling_price": "5.00",  # Triggers loss-maker insight
            "extra_cost_per_unit": "0.00",
            "stock_quantity": "3",
        },
    )

    for url in ["/", "/products/", "/sales/", "/dead-stock/", "/insights/"]:
        html = client.get(url).get_data(as_text=True)
        assert payload not in html, f"Unescaped script tag found on {url}"
        assert "&lt;script&gt;" in html or url == "/"


def test_demo_data_renders_dashboard_dead_stock_and_insights(app, client) -> None:
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        load_demo_data(conn)
    finally:
        conn.close()

    dash = client.get("/")
    assert dash.status_code == 200
    assert "RoastCraft House Beans" in dash.get_data(as_text=True)

    dead = client.get("/dead-stock/?days=90")
    assert dead.status_code == 200
    dead_html = dead.get_data(as_text=True)
    assert "No Sales History (2)" in dead_html
    assert "Hazelnut Artisan Syrup" in dead_html
    assert "Canvas Barista Apron" in dead_html

    bad_days = client.get("/dead-stock/?days=-10")
    assert bad_days.status_code == 200
    assert "must be at least 1" in bad_days.get_data(as_text=True)

    insights_crit = client.get("/insights/?severity=critical")
    assert insights_crit.status_code == 200
    crit_html = insights_crit.get_data(as_text=True)
    assert "Calculation:" in crit_html
    assert "Digital Espresso Scale" in crit_html


def test_404_error_page(client) -> None:
    resp = client.get("/does-not-exist")
    assert resp.status_code == 404
    assert "Return to Dashboard" in resp.get_data(as_text=True)
