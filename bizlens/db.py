"""SQLite persistence layer for BizLens using parameterized SQL queries."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

from bizlens.calculations import round_money
from bizlens.config import LOW_STOCK_THRESHOLD

LOW_STOCK_SETTING_KEY = "default_low_stock_threshold"


class BizLensDBError(Exception):
    """Base database error."""


class DuplicateSKUError(BizLensDBError):
    """Raised when attempting to save a product with an existing SKU."""


class ProductNotFoundError(BizLensDBError):
    """Raised when a requested product ID does not exist."""


class SaleNotFoundError(BizLensDBError):
    """Raised when a requested sale ID does not exist."""


class InsufficientStockError(BizLensDBError):
    """Raised when a sale requests more units than are currently in stock."""

    def __init__(self, available: int, requested: int, sku: str) -> None:
        self.available = available
        self.requested = requested
        self.sku = sku
        super().__init__(
            f"Insufficient stock for {sku}: {available} available, {requested} requested."
        )


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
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

CREATE TABLE IF NOT EXISTS sales (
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

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inventory_movements (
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

CREATE INDEX IF NOT EXISTS idx_sales_product_id ON sales(product_id);
CREATE INDEX IF NOT EXISTS idx_sales_sale_date ON sales(sale_date);
CREATE INDEX IF NOT EXISTS idx_movements_product_id ON inventory_movements(product_id);
CREATE INDEX IF NOT EXISTS idx_movements_created_at ON inventory_movements(created_at);
CREATE INDEX IF NOT EXISTS idx_movements_reason ON inventory_movements(reason);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _money_str(value: Decimal | str | int) -> str:
    return f"{round_money(value):.2f}"


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open a configured SQLite connection with foreign keys enabled."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Apply safe, idempotent in-place schema upgrades for existing databases."""
    columns = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(products)").fetchall()
    }
    if "reorder_level" not in columns:
        conn.execute(
            "ALTER TABLE products ADD COLUMN reorder_level INTEGER NULL CHECK (reorder_level >= 0)"
        )


def init_db(db_path: str | Path) -> None:
    """Create database tables, indexes, and apply safe migrations if needed."""
    conn = get_connection(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript(SCHEMA_SQL)
        _migrate_schema(conn)
        conn.commit()
    finally:
        conn.close()


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    """Fetch a persisted setting value by key."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    return str(row["value"])


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Insert or update a persisted setting value."""
    with conn:
        conn.execute(
            """
            INSERT INTO settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, _now_iso()),
        )


def get_default_low_stock_threshold(
    conn: sqlite3.Connection,
    fallback: int = LOW_STOCK_THRESHOLD,
) -> int:
    """Return the persisted global default low-stock threshold (or fallback)."""
    raw = get_setting(conn, LOW_STOCK_SETTING_KEY)
    if raw is None:
        return int(fallback)
    try:
        parsed = int(raw)
    except ValueError:
        return int(fallback)
    return parsed if parsed >= 0 else int(fallback)


def set_default_low_stock_threshold(conn: sqlite3.Connection, threshold: int) -> None:
    """Persist the global default low-stock alert threshold."""
    value = int(threshold)
    if value < 0:
        raise ValueError("Default low-stock threshold cannot be negative.")
    set_setting(conn, LOW_STOCK_SETTING_KEY, str(value))


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def count_records(conn: sqlite3.Connection) -> tuple[int, int]:
    """Return (product_count, sales_count)."""
    prod_count = int(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0])
    sales_count = int(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0])
    return prod_count, sales_count


def list_products(conn: sqlite3.Connection, search: str = "") -> list[dict[str, Any]]:
    """List products ordered by name, with optional SKU/name search."""
    term = search.strip()
    if term:
        like_term = f"%{term}%"
        rows = conn.execute(
            """
            SELECT id, sku, name, purchase_cost, selling_price,
                   extra_cost_per_unit, stock_quantity, reorder_level,
                   created_at, updated_at
            FROM products
            WHERE sku LIKE ? OR name LIKE ?
            ORDER BY name COLLATE NOCASE ASC, sku ASC
            """,
            (like_term, like_term),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT id, sku, name, purchase_cost, selling_price,
                   extra_cost_per_unit, stock_quantity, reorder_level,
                   created_at, updated_at
            FROM products
            ORDER BY name COLLATE NOCASE ASC, sku ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def list_products_with_last_sale(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return products joined with their most recent sale date and sale count."""
    rows = conn.execute(
        """
        SELECT
            p.id,
            p.sku,
            p.name,
            p.purchase_cost,
            p.selling_price,
            p.extra_cost_per_unit,
            p.stock_quantity,
            p.reorder_level,
            p.created_at,
            p.updated_at,
            s.last_sale_date,
            COALESCE(s.sale_count, 0) AS sale_count,
            COALESCE(s.units_sold, 0) AS units_sold
        FROM products p
        LEFT JOIN (
            SELECT
                product_id,
                MAX(sale_date) AS last_sale_date,
                COUNT(*) AS sale_count,
                SUM(quantity) AS units_sold
            FROM sales
            WHERE product_id IS NOT NULL
            GROUP BY product_id
        ) s ON s.product_id = p.id
        ORDER BY p.name COLLATE NOCASE ASC, p.sku ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_product(conn: sqlite3.Connection, product_id: int) -> dict[str, Any] | None:
    """Fetch a single product by ID."""
    row = conn.execute(
        """
        SELECT id, sku, name, purchase_cost, selling_price,
               extra_cost_per_unit, stock_quantity, reorder_level,
               created_at, updated_at
        FROM products
        WHERE id = ?
        """,
        (product_id,),
    ).fetchone()
    return _row_to_dict(row)


def _insert_movement(
    conn: sqlite3.Connection,
    *,
    product_id: int | None,
    product_sku: str,
    product_name: str,
    reason: str,
    quantity_change: int,
    stock_before: int,
    stock_after: int,
    created_at: str,
    sale_id: int | None = None,
    note: str = "",
) -> None:
    """Append an inventory movement row inside the caller's active transaction."""
    delta = int(quantity_change)
    if delta == 0:
        return
    conn.execute(
        """
        INSERT INTO inventory_movements (
            product_id, product_sku, product_name, sale_id,
            reason, quantity_change, stock_before, stock_after,
            note, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            product_id,
            product_sku.strip().upper(),
            product_name.strip(),
            sale_id,
            reason,
            delta,
            int(stock_before),
            int(stock_after),
            note.strip(),
            created_at,
        ),
    )


def create_product(
    conn: sqlite3.Connection,
    *,
    sku: str,
    name: str,
    purchase_cost: Decimal,
    selling_price: Decimal,
    extra_cost_per_unit: Decimal,
    stock_quantity: int,
    reorder_level: int | None = None,
    created_at: str | None = None,
    initial_note: str = "Opening stock",
) -> int:
    """Insert a new product (and opening movement when stock > 0) atomically."""
    timestamp = created_at or _now_iso()
    norm_sku = sku.strip().upper()
    norm_name = name.strip()
    qty = int(stock_quantity)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        cursor = conn.execute(
            """
            INSERT INTO products (
                sku, name, purchase_cost, selling_price,
                extra_cost_per_unit, stock_quantity, reorder_level,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                norm_sku,
                norm_name,
                _money_str(purchase_cost),
                _money_str(selling_price),
                _money_str(extra_cost_per_unit),
                qty,
                None if reorder_level is None else int(reorder_level),
                timestamp,
                timestamp,
            ),
        )
        product_id = int(cursor.lastrowid)
        if qty > 0:
            _insert_movement(
                conn,
                product_id=product_id,
                product_sku=norm_sku,
                product_name=norm_name,
                reason="initial_stock",
                quantity_change=qty,
                stock_before=0,
                stock_after=qty,
                note=initial_note,
                created_at=timestamp,
            )
        conn.commit()
        return product_id
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise DuplicateSKUError(f"A product with SKU '{norm_sku}' already exists.") from exc
    except Exception:
        conn.rollback()
        raise


def list_existing_skus(conn: sqlite3.Connection) -> set[str]:
    """Return the set of all existing product SKUs normalized to uppercase."""
    rows = conn.execute("SELECT UPPER(sku) FROM products").fetchall()
    return {str(row[0]) for row in rows}


def create_products_bulk(
    conn: sqlite3.Connection,
    products: Sequence[Mapping[str, Any]],
) -> int:
    """Insert multiple products and positive opening movements atomically.

    If any row fails (e.g., duplicate SKU or constraint violation), the entire
    batch (including all movements) is rolled back so zero rows are saved.
    """
    if not products:
        return 0

    timestamp = _now_iso()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        for item in products:
            sku = str(item["sku"]).strip().upper()
            name = str(item["name"]).strip()
            qty = int(item["stock_quantity"])
            raw_rl = item.get("reorder_level")
            reorder_val = None if raw_rl is None else int(raw_rl)
            cursor = conn.execute(
                """
                INSERT INTO products (
                    sku, name, purchase_cost, selling_price,
                    extra_cost_per_unit, stock_quantity, reorder_level,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sku,
                    name,
                    _money_str(item["purchase_cost"]),
                    _money_str(item["selling_price"]),
                    _money_str(item["extra_cost_per_unit"]),
                    qty,
                    reorder_val,
                    timestamp,
                    timestamp,
                ),
            )
            product_id = int(cursor.lastrowid)
            if qty > 0:
                _insert_movement(
                    conn,
                    product_id=product_id,
                    product_sku=sku,
                    product_name=name,
                    reason="csv_import",
                    quantity_change=qty,
                    stock_before=0,
                    stock_after=qty,
                    note="Imported via CSV",
                    created_at=timestamp,
                )
        conn.commit()
        return len(products)
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise DuplicateSKUError(
            "Import cancelled: one or more SKUs already exist in the database. No products were saved."
        ) from exc
    except Exception:
        conn.rollback()
        raise


def update_product(
    conn: sqlite3.Connection,
    product_id: int,
    *,
    sku: str,
    name: str,
    purchase_cost: Decimal,
    selling_price: Decimal,
    extra_cost_per_unit: Decimal,
    stock_quantity: int,
    reorder_level: int | None = None,
    adjustment_note: str = "",
) -> None:
    """Update an existing product and atomically log stock change if quantity changed."""
    norm_sku = sku.strip().upper()
    norm_name = name.strip()
    new_stock = int(stock_quantity)
    now = _now_iso()

    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing = get_product(conn, int(product_id))
        if existing is None:
            raise ProductNotFoundError(f"Product {product_id} was not found.")

        old_stock = int(existing["stock_quantity"])
        conn.execute(
            """
            UPDATE products
            SET sku = ?,
                name = ?,
                purchase_cost = ?,
                selling_price = ?,
                extra_cost_per_unit = ?,
                stock_quantity = ?,
                reorder_level = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                norm_sku,
                norm_name,
                _money_str(purchase_cost),
                _money_str(selling_price),
                _money_str(extra_cost_per_unit),
                new_stock,
                None if reorder_level is None else int(reorder_level),
                now,
                int(product_id),
            ),
        )
        delta = new_stock - old_stock
        if delta != 0:
            _insert_movement(
                conn,
                product_id=int(product_id),
                product_sku=norm_sku,
                product_name=norm_name,
                reason="manual_adjustment",
                quantity_change=delta,
                stock_before=old_stock,
                stock_after=new_stock,
                note=adjustment_note,
                created_at=now,
            )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise DuplicateSKUError(f"A product with SKU '{norm_sku}' already exists.") from exc
    except Exception:
        conn.rollback()
        raise


def delete_product(conn: sqlite3.Connection, product_id: int) -> dict[str, Any]:
    """Delete a product while preserving historical sales snapshots."""
    with conn:
        existing = get_product(conn, int(product_id))
        if existing is None:
            raise ProductNotFoundError(f"Product {product_id} was not found.")
        conn.execute("DELETE FROM products WHERE id = ?", (int(product_id),))
        return existing


def list_sales(
    conn: sqlite3.Connection,
    *,
    limit: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> list[dict[str, Any]]:
    """List sales ordered by most recent sale date and ID, with optional date bounds."""
    clauses: list[str] = []
    params: list[Any] = []

    if start_date is not None:
        clauses.append("sale_date >= ?")
        params.append(start_date.isoformat())
    if end_date is not None:
        clauses.append("sale_date <= ?")
        params.append(end_date.isoformat())

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT id, product_id, product_sku, product_name, quantity,
               actual_selling_price, unit_purchase_cost, unit_extra_cost,
               sale_date, created_at
        FROM sales
        {where_sql}
        ORDER BY sale_date DESC, id DESC
    """
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))

    rows = conn.execute(sql, tuple(params)).fetchall()
    return [dict(r) for r in rows]


def record_sale(
    conn: sqlite3.Connection,
    *,
    product_id: int,
    quantity: int,
    actual_selling_price: Decimal,
    sale_date: date,
    decrement_stock: bool = True,
) -> int:
    """Record a sale with a cost snapshot and atomically decrement stock."""
    qty = int(quantity)
    now = _now_iso()

    conn.execute("BEGIN IMMEDIATE;")
    try:
        product = get_product(conn, int(product_id))
        if product is None:
            raise ProductNotFoundError(f"Product {product_id} was not found.")

        if decrement_stock:
            stock_before = int(product["stock_quantity"])
            cursor = conn.execute(
                """
                UPDATE products
                SET stock_quantity = stock_quantity - ?,
                    updated_at = ?
                WHERE id = ? AND stock_quantity >= ?
                """,
                (qty, now, int(product_id), qty),
            )
            if cursor.rowcount != 1:
                raise InsufficientStockError(
                    available=stock_before,
                    requested=qty,
                    sku=str(product["sku"]),
                )
        else:
            stock_before = int(product["stock_quantity"])

        cursor = conn.execute(
            """
            INSERT INTO sales (
                product_id, product_sku, product_name, quantity,
                actual_selling_price, unit_purchase_cost, unit_extra_cost,
                sale_date, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(product["id"]),
                str(product["sku"]),
                str(product["name"]),
                qty,
                _money_str(actual_selling_price),
                str(product["purchase_cost"]),
                str(product["extra_cost_per_unit"]),
                sale_date.isoformat(),
                now,
            ),
        )
        sale_id = int(cursor.lastrowid)
        if decrement_stock:
            _insert_movement(
                conn,
                product_id=int(product["id"]),
                product_sku=str(product["sku"]),
                product_name=str(product["name"]),
                sale_id=sale_id,
                reason="sale",
                quantity_change=-qty,
                stock_before=stock_before,
                stock_after=stock_before - qty,
                note=f"Sale #{sale_id} ({sale_date.isoformat()})",
                created_at=now,
            )
        conn.commit()
        return sale_id
    except Exception:
        conn.rollback()
        raise


def delete_sale(conn: sqlite3.Connection, sale_id: int) -> dict[str, Any]:
    """Delete a sale record and restore product stock (with movement log) atomically."""
    now = _now_iso()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        row = conn.execute(
            """
            SELECT id, product_id, product_sku, product_name, quantity,
                   actual_selling_price, unit_purchase_cost, unit_extra_cost,
                   sale_date, created_at
            FROM sales
            WHERE id = ?
            """,
            (int(sale_id),),
        ).fetchone()
        if row is None:
            raise SaleNotFoundError(f"Sale {sale_id} was not found.")

        sale = dict(row)
        conn.execute("DELETE FROM sales WHERE id = ?", (int(sale_id),))

        if sale["product_id"] is not None:
            product = get_product(conn, int(sale["product_id"]))
            if product is not None:
                stock_before = int(product["stock_quantity"])
                qty = int(sale["quantity"])
                conn.execute(
                    """
                    UPDATE products
                    SET stock_quantity = stock_quantity + ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (qty, now, int(sale["product_id"])),
                )
                _insert_movement(
                    conn,
                    product_id=int(product["id"]),
                    product_sku=str(product["sku"]),
                    product_name=str(product["name"]),
                    sale_id=None,
                    reason="sale_deleted",
                    quantity_change=qty,
                    stock_before=stock_before,
                    stock_after=stock_before + qty,
                    note=f"Sale #{sale['id']} deleted ({sale['sale_date']})",
                    created_at=now,
                )
        conn.commit()
        return sale
    except Exception:
        conn.rollback()
        raise


def list_inventory_movements(
    conn: sqlite3.Connection,
    *,
    product_id: int | None = None,
    reason: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    search: str = "",
    page: int = 1,
    per_page: int = 50,
) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
    """Query paginated inventory movements with parameterized filters and summary totals."""
    clauses: list[str] = []
    params: list[Any] = []

    if product_id is not None:
        clauses.append("product_id = ?")
        params.append(int(product_id))
    if reason:
        clauses.append("reason = ?")
        params.append(reason)
    if start_date is not None:
        clauses.append("substr(created_at, 1, 10) >= ?")
        params.append(start_date.isoformat())
    if end_date is not None:
        clauses.append("substr(created_at, 1, 10) <= ?")
        params.append(end_date.isoformat())
    term = search.strip()
    if term:
        like_term = f"%{term}%"
        clauses.append("(product_sku LIKE ? OR product_name LIKE ? OR note LIKE ?)")
        params.extend([like_term, like_term, like_term])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    summary_row = conn.execute(
        f"""
        SELECT
            COUNT(*) AS total_count,
            COALESCE(SUM(CASE WHEN quantity_change > 0 THEN quantity_change ELSE 0 END), 0) AS units_in,
            COALESCE(SUM(CASE WHEN quantity_change < 0 THEN ABS(quantity_change) ELSE 0 END), 0) AS units_out,
            COALESCE(SUM(quantity_change), 0) AS net_change
        FROM inventory_movements
        {where_sql}
        """,
        tuple(params),
    ).fetchone()

    total_count = int(summary_row["total_count"])
    summary = {
        "total_movements": total_count,
        "units_in": int(summary_row["units_in"]),
        "units_out": int(summary_row["units_out"]),
        "net_change": int(summary_row["net_change"]),
    }

    safe_per_page = max(1, int(per_page))
    safe_page = max(1, int(page))
    offset = (safe_page - 1) * safe_per_page

    rows = conn.execute(
        f"""
        SELECT id, product_id, product_sku, product_name, sale_id,
               reason, quantity_change, stock_before, stock_after,
               note, created_at
        FROM inventory_movements
        {where_sql}
        ORDER BY created_at DESC, id DESC
        LIMIT ? OFFSET ?
        """,
        (*params, safe_per_page, offset),
    ).fetchall()
    return [dict(r) for r in rows], total_count, summary


def clear_all_data(conn: sqlite3.Connection) -> None:
    """Remove all movements, sales, and products (used by explicit demo reset / tests)."""
    with conn:
        conn.execute("DELETE FROM inventory_movements")
        conn.execute("DELETE FROM sales")
        conn.execute("DELETE FROM products")
