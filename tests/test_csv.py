"""Tests for safe product CSV import, preview, confirmation, rollback, and export."""

from __future__ import annotations

import csv
import io
import re
from decimal import Decimal
from pathlib import Path

import pytest

from bizlens import create_app
from bizlens.config import TestConfig
from bizlens.csv_io import (
    export_products_csv,
    parse_and_validate_products_csv,
    sample_products_csv,
    sanitize_csv_cell,
)
from bizlens.db import (
    DuplicateSKUError,
    create_product,
    create_products_bulk,
    get_connection,
    list_products,
)
from bizlens.demo_data import load_demo_data

CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')
TOKEN_RE = re.compile(r'name="preview_token"\s+value="([^"]+)"')


@pytest.fixture()
def app(tmp_path: Path):
    db_file = tmp_path / "csv_routes_test.db"
    return create_app(TestConfig, DATABASE_PATH=str(db_file))


@pytest.fixture()
def client(app):
    return app.test_client()


def _csrf(client, url: str = "/products/import") -> str:
    resp = client.get(url)
    assert resp.status_code == 200
    m = CSRF_RE.search(resp.get_data(as_text=True))
    assert m is not None
    return m.group(1)


def _upload(client, token: str, content: bytes, filename: str = "products.csv"):
    return client.post(
        "/products/import",
        data={
            "csrf_token": token,
            "csv_file": (io.BytesIO(content), filename),
        },
        content_type="multipart/form-data",
    )


def test_sanitize_csv_cell_neutralizes_formula_injection() -> None:
    assert sanitize_csv_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert sanitize_csv_cell("+1+1") == "'+1+1"
    assert sanitize_csv_cell("-2+3") == "'-2+3"
    assert sanitize_csv_cell("@cmd") == "'@cmd"
    assert sanitize_csv_cell("  =1+1") == "'  =1+1"
    assert sanitize_csv_cell("\t=1+1") == "'\t=1+1"
    assert sanitize_csv_cell("\r=1+1") == "'\r=1+1"
    assert sanitize_csv_cell("Ceramic Mug") == "Ceramic Mug"
    assert sanitize_csv_cell("12.50") == "12.50"
    assert sanitize_csv_cell(None) == ""


def test_sample_csv_validates_cleanly_and_avoids_demo_skus(db_conn) -> None:
    load_demo_data(db_conn)
    existing = {p["sku"] for p in list_products(db_conn)}

    raw = sample_products_csv().encode("utf-8")
    result = parse_and_validate_products_csv(raw, existing)
    assert result.can_import is True
    assert result.valid_count == 3
    assert result.duplicate_count == 0
    assert result.invalid_count == 0


def test_export_products_csv_escapes_formulas() -> None:
    csv_text = export_products_csv(
        [
            {
                "sku": "SAFE-1",
                "name": "=HYPERLINK(\"http://evil.example\",\"click\")",
                "purchase_cost": "4.00",
                "selling_price": "9.50",
                "extra_cost_per_unit": "0.50",
                "stock_quantity": 10,
            }
        ]
    )
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert rows[0] == [
        "sku",
        "name",
        "purchase_cost",
        "selling_price",
        "extra_cost_per_unit",
        "stock_quantity",
        "reorder_level",
    ]
    assert rows[1][1].startswith("'=HYPERLINK(")
    assert rows[1][2] == "4.00"
    assert rows[1][6] == ""


def test_parse_csv_file_level_errors() -> None:
    assert not parse_and_validate_products_csv(b"", set()).can_import
    assert "empty" in parse_and_validate_products_csv(b"", set()).file_errors[0].lower()

    oversized = b"a" * 100
    over = parse_and_validate_products_csv(oversized, set(), max_bytes=50)
    assert not over.can_import
    assert "maximum allowed size" in over.file_errors[0]

    binary = parse_and_validate_products_csv(b"sku,name\x00bad", set())
    assert not binary.can_import
    assert "binary" in binary.file_errors[0].lower()

    bad_utf8 = parse_and_validate_products_csv(b"\xff\xfe", set())
    assert not bad_utf8.can_import
    assert "UTF-8" in bad_utf8.file_errors[0]

    missing_col = parse_and_validate_products_csv(b"sku,name\nA1,Item\n", set())
    assert not missing_col.can_import
    assert "Missing required column" in missing_col.file_errors[0]

    dup_header = parse_and_validate_products_csv(
        b"sku,sku,name,purchase_cost,selling_price,stock_quantity\n", set()
    )
    assert not dup_header.can_import
    assert "duplicate column" in dup_header.file_errors[0].lower()

    header_only = parse_and_validate_products_csv(
        b"sku,name,purchase_cost,selling_price,stock_quantity\n", set()
    )
    assert not header_only.can_import
    assert "no product data rows" in header_only.file_errors[0].lower()


def test_parse_csv_detects_optional_col_bom_invalids_and_duplicates() -> None:
    # UTF-8 BOM, blank line, omitted extra_cost_per_unit, ignored column
    good_csv = (
        "\ufeffsku,name,purchase_cost,selling_price,stock_quantity,notes\r\n"
        "csv-01,Alpha Item,2.00,5.00,10,promo\r\n"
        "\r\n"
        "csv-02,Zero Price Sample,1.50,0.00,5,sample\r\n"
    ).encode("utf-8")
    good = parse_and_validate_products_csv(good_csv, set())
    assert good.can_import is True
    assert good.valid_count == 2
    assert good.ignored_columns == ["notes"]
    assert good.rows[0].cleaned["sku"] == "CSV-01"
    assert good.rows[0].cleaned["extra_cost_per_unit"] == "0.00"

    # Mixed valid + invalid + DB duplicate + in-file duplicate + ragged row
    mixed_csv = (
        "sku,name,purchase_cost,selling_price,extra_cost_per_unit,stock_quantity\n"
        "NEW-1,Valid Product,3.00,9.00,0.50,4\n"
        "exist-1,Matches Catalog,3.00,9.00,0.00,4\n"
        "new-1,Matches Earlier Row,3.00,9.00,0.00,4\n"
        "BAD SKU!,Negative Cost,-2.00,9.123,0.00,1.5\n"
        "RAG-1,Extra,Comma,1.00,2.00,0.00,3\n"
    ).encode("utf-8")
    mixed = parse_and_validate_products_csv(mixed_csv, {"EXIST-1"})
    assert mixed.can_import is False
    assert mixed.valid_count == 1
    assert mixed.duplicate_count == 2
    assert mixed.invalid_count == 2
    assert mixed.rows[1].status == "duplicate"
    assert mixed.rows[2].status == "duplicate"
    assert mixed.rows[3].status == "invalid"
    assert mixed.rows[4].status == "invalid"


def test_parse_csv_enforces_max_rows() -> None:
    lines = ["sku,name,purchase_cost,selling_price,stock_quantity"]
    for i in range(5):
        lines.append(f"R-{i},Item {i},1.00,2.00,1")
    result = parse_and_validate_products_csv("\n".join(lines).encode("utf-8"), set(), max_rows=3)
    assert not result.can_import
    assert "maximum limit of 3" in result.file_errors[0]


def test_bulk_insert_rolls_back_all_rows_on_failure(db_conn) -> None:
    create_product(
        db_conn,
        sku="EXISTING-SKU",
        name="Already Here",
        purchase_cost=Decimal("2.00"),
        selling_price=Decimal("5.00"),
        extra_cost_per_unit=Decimal("0.00"),
        stock_quantity=10,
    )

    batch = [
        {
            "sku": "NEW-A",
            "name": "Should Roll Back A",
            "purchase_cost": Decimal("1.00"),
            "selling_price": Decimal("3.00"),
            "extra_cost_per_unit": Decimal("0.00"),
            "stock_quantity": 5,
        },
        {
            "sku": "NEW-B",
            "name": "Should Roll Back B",
            "purchase_cost": Decimal("2.00"),
            "selling_price": Decimal("4.00"),
            "extra_cost_per_unit": Decimal("0.00"),
            "stock_quantity": 5,
        },
        {
            "sku": "existing-sku",  # Case-insensitive collision on row 3!
            "name": "Colliding Row",
            "purchase_cost": Decimal("1.00"),
            "selling_price": Decimal("2.00"),
            "extra_cost_per_unit": Decimal("0.00"),
            "stock_quantity": 1,
        },
    ]

    with pytest.raises(DuplicateSKUError):
        create_products_bulk(db_conn, batch)

    # Confirm ZERO new rows persisted
    skus = [p["sku"] for p in list_products(db_conn)]
    assert skus == ["EXISTING-SKU"]


def test_csv_download_routes_and_csrf_protection(app, client) -> None:
    # Seed a formula-injection product name
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        create_product(
            conn,
            sku="FORM-1",
            name="=cmd|' /C calc'!A0",
            purchase_cost=Decimal("1.00"),
            selling_price=Decimal("5.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=2,
        )
    finally:
        conn.close()

    sample = client.get("/products/sample-csv")
    assert sample.status_code == 200
    assert "text/csv" in sample.headers.get("Content-Type", "")
    assert "bizlens-sample-products.csv" in sample.headers.get("Content-Disposition", "")
    assert sample.headers.get("X-Content-Type-Options") == "nosniff"

    exported = client.get("/products/export")
    assert exported.status_code == 200
    assert "bizlens-products.csv" in exported.headers.get("Content-Disposition", "")
    assert "'=cmd|' /C calc'!A0" in exported.get_data(as_text=True)

    # Import page security headers & no external URLs / inline styles
    imp = client.get("/products/import")
    assert imp.status_code == 200
    imp_html = imp.get_data(as_text=True)
    assert "default-src 'self'" in imp.headers.get("Content-Security-Policy", "")
    assert "https://" not in imp_html
    assert "http://" not in imp_html
    assert 'style="' not in imp_html.lower()

    # CSRF blocks POST upload, confirm, and cancel without token
    assert client.post("/products/import").status_code == 400
    assert client.post("/products/import/confirm").status_code == 400
    assert client.post("/products/import/cancel").status_code == 400


def test_csv_import_full_flow_confirm_replay_and_cancel(app, client) -> None:
    token = _csrf(client)
    valid_csv = sample_products_csv().encode("utf-8")

    # Reject non-.csv file extension
    bad_ext = _upload(client, token, valid_csv, filename="products.txt")
    assert "Only .csv files are accepted." in bad_ext.get_data(as_text=True)

    # Reject oversized CSV (> 512 KB)
    big_csv = b"sku,name,purchase_cost,selling_price,stock_quantity\n" + (b"x" * (513 * 1024))
    oversized = _upload(client, token, big_csv, filename="huge.csv")
    assert "maximum allowed size of 512 KB" in oversized.get_data(as_text=True)

    # Preview valid CSV -> nothing saved yet!
    preview_resp = _upload(client, token, valid_csv)
    assert preview_resp.status_code == 200
    html = preview_resp.get_data(as_text=True)
    assert "Ready to import" in html
    assert "Confirm &amp; Import 3 Product(s)" in html
    token_match = TOKEN_RE.search(html)
    assert token_match is not None
    preview_token = token_match.group(1)

    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        assert list_products(conn) == []
    finally:
        conn.close()

    # Cancel discards preview
    cancel_resp = client.post(
        "/products/import/cancel",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    assert "cancelled" in cancel_resp.get_data(as_text=True).lower()

    # Reusing cancelled token fails safely
    stale_confirm = client.post(
        "/products/import/confirm",
        data={"csrf_token": token, "preview_token": preview_token},
        follow_redirects=True,
    )
    assert "expired or is invalid" in stale_confirm.get_data(as_text=True).lower()

    # Upload again and confirm -> all 3 products saved
    preview_resp2 = _upload(client, token, valid_csv)
    preview_token2 = TOKEN_RE.search(preview_resp2.get_data(as_text=True)).group(1)
    confirmed = client.post(
        "/products/import/confirm",
        data={"csrf_token": token, "preview_token": preview_token2},
        follow_redirects=True,
    )
    assert confirmed.status_code == 200
    assert "Successfully imported 3 product(s)" in confirmed.get_data(as_text=True)
    assert "IMP-MUG-12" in confirmed.get_data(as_text=True)

    # Replaying single-use confirm token is rejected
    replay = client.post(
        "/products/import/confirm",
        data={"csrf_token": token, "preview_token": preview_token2},
        follow_redirects=True,
    )
    assert "expired or is invalid" in replay.get_data(as_text=True).lower()


def test_csv_import_blocks_invalid_rows_and_rolls_back_race_condition(app, client) -> None:
    token = _csrf(client)

    # Upload 1 valid + 1 invalid -> NO confirm button, ZERO rows saved
    mixed_csv = (
        "sku,name,purchase_cost,selling_price,extra_cost_per_unit,stock_quantity\n"
        "OK-01,Good Item,4.00,10.00,0.50,5\n"
        "BAD-01,Bad Price Item,-1.00,10.00,0.00,5\n"
    ).encode("utf-8")
    resp = _upload(client, token, mixed_csv)
    html = resp.get_data(as_text=True)
    assert "Nothing was saved." in html
    assert "Blocked — fix errors" in html
    assert "Confirm &amp; Import" not in html
    assert "Purchase cost cannot be negative." in html

    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        assert list_products(conn) == []
    finally:
        conn.close()

    # Race-condition rollback test: upload valid CSV, then insert conflicting SKU before Confirm
    valid_csv = (
        "sku,name,purchase_cost,selling_price,extra_cost_per_unit,stock_quantity\n"
        "RACE-1,First Row,2.00,6.00,0.00,10\n"
        "RACE-2,Second Row,3.00,8.00,0.00,10\n"
    ).encode("utf-8")
    prev = _upload(client, token, valid_csv)
    ptoken = TOKEN_RE.search(prev.get_data(as_text=True)).group(1)

    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        create_product(
            conn,
            sku="RACE-2",
            name="Inserted Concurrently",
            purchase_cost=Decimal("5.00"),
            selling_price=Decimal("9.00"),
            extra_cost_per_unit=Decimal("0.00"),
            stock_quantity=1,
        )
    finally:
        conn.close()

    race_resp = client.post(
        "/products/import/confirm",
        data={"csrf_token": token, "preview_token": ptoken},
        follow_redirects=True,
    )
    assert "No products were saved." in race_resp.get_data(as_text=True)

    # RACE-1 must NOT have been inserted!
    conn = get_connection(app.config["DATABASE_PATH"])
    try:
        products = list_products(conn)
        assert [p["sku"] for p in products] == ["RACE-2"]
        assert products[0]["name"] == "Inserted Concurrently"
    finally:
        conn.close()
