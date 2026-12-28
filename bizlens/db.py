"""SQLite persistence layer for BizLens using parameterized SQL queries."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

from bizlens.calculations import round_money
from bizlens.config import DEFAULT_CURRENCY_CODE, LOW_STOCK_THRESHOLD, SUPPORTED_CURRENCIES

LOW_STOCK_SETTING_KEY = "default_low_stock_threshold"
CURRENCY_SETTING_KEY = "currency_code"


class BizLensDBError(Exception):
    """Base database error."""


class DuplicateSKUError(BizLensDBError):
    """Raised when attempting to save a product with an existing SKU."""


class ProductNotFoundError(BizLensDBError):
    """Raised when a requested product ID does not exist."""


class SaleNotFoundError(BizLensDBError):
    """Raised when a requested sale ID does not exist."""


class DuplicateSupplierError(BizLensDBError):
    """Raised when attempting to save a supplier with an existing name."""


class SupplierNotFoundError(BizLensDBError):
    """Raised when a requested supplier ID does not exist."""


class PurchaseNotFoundError(BizLensDBError):
    """Raised when a requested purchase ID does not exist."""


class InvalidPurchaseStateError(BizLensDBError):
    """Raised when a purchase action is not allowed for its current status."""


class InsufficientStockError(BizLensDBError):
    """Raised when an operation requests more units than are currently in stock."""

    def __init__(self, available: int, requested: int, sku: str) -> None:
        self.available = available
        self.requested = requested
        self.sku = sku
        super().__init__(
            f"Insufficient stock for {sku}: {available} available, {requested} requested."
        )


class StaleStockError(BizLensDBError):
    """Raised when a product's stock changed between opening and submitting an edit."""

    def __init__(self, expected: int, current: int, sku: str) -> None:
        self.expected = expected
        self.current = current
        self.sku = sku
        super().__init__(
            f"Stock for {sku} changed since you opened this form "
            f"(expected {expected}, current system stock is {current}). "
            "Please reload and review before saving."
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

CREATE TABLE IF NOT EXISTS suppliers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    contact_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_id INTEGER NULL,
    supplier_name TEXT NOT NULL,
    product_id INTEGER NULL,
    product_sku TEXT NOT NULL,
    product_name TEXT NOT NULL,
    reference_number TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost TEXT NOT NULL,
    extra_cost_per_unit TEXT NOT NULL DEFAULT '0.00',
    total_cost TEXT NOT NULL,
    purchase_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ordered', 'received', 'reversed')),
    received_at TEXT NULL,
    reversed_at TEXT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (supplier_id) REFERENCES suppliers(id) ON DELETE SET NULL,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS inventory_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NULL,
    product_sku TEXT NOT NULL,
    product_name TEXT NOT NULL,
    sale_id INTEGER NULL,
    purchase_id INTEGER NULL,
    reason TEXT NOT NULL CHECK (
        reason IN (
            'sale',
            'sale_deleted',
            'manual_adjustment',
            'initial_stock',
            'csv_import',
            'purchase_received',
            'purchase_reversed'
        )
    ),
    quantity_change INTEGER NOT NULL CHECK (quantity_change != 0),
    stock_before INTEGER NOT NULL CHECK (stock_before >= 0),
    stock_after INTEGER NOT NULL CHECK (stock_after >= 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    CHECK (stock_after = stock_before + quantity_change),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE SET NULL,
    FOREIGN KEY (sale_id) REFERENCES sales(id) ON DELETE SET NULL,
    FOREIGN KEY (purchase_id) REFERENCES purchases(id) ON DELETE SET NULL
);
"""

INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_sales_product_id ON sales(product_id);
CREATE INDEX IF NOT EXISTS idx_sales_sale_date ON sales(sale_date);
CREATE INDEX IF NOT EXISTS idx_purchases_supplier_id ON purchases(supplier_id);
CREATE INDEX IF NOT EXISTS idx_purchases_product_id ON purchases(product_id);
CREATE INDEX IF NOT EXISTS idx_purchases_purchase_date ON purchases(purchase_date);
CREATE INDEX IF NOT EXISTS idx_purchases_status ON purchases(status);
CREATE INDEX IF NOT EXISTS idx_movements_product_id ON inventory_movements(product_id);
CREATE INDEX IF NOT EXISTS idx_movements_purchase_id ON inventory_movements(purchase_id);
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


def _migrate_inventory_movements_for_purchases(conn: sqlite3.Connection) -> None:
    """Safely rebuild inventory_movements to allow purchase_id and purchase reasons."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'inventory_movements'"
    ).fetchone()
    if row is None or not row["sql"]:
        return

    table_sql = str(row["sql"])
    if "purchase_received" in table_sql and "purchase_id" in table_sql:
        return

    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        conn.execute("BEGIN;")
        conn.execute(
            """
            CREATE TABLE inventory_movements_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NULL,
                product_sku TEXT NOT NULL,
                product_name TEXT NOT NULL,
                sale_id INTEGER NULL,
                purchase_id INTEGER NULL,
                reason TEXT NOT NULL CHECK (
                    reason IN (
                        'sale',
                        'sale_deleted',
                        'manual_adjustment',
                        'initial_stock',
                        'csv_import',
                        'purchase_received',
                        'purchase_reversed'
                    )
                ),
                quantity_change INTEGER NOT NULL CHECK (quantity_change != 0),
                stock_before INTEGER NOT NULL CHECK (stock_before >= 0),
                stock_after INTEGER NOT NULL CHECK (stock_after >= 0),
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                CHECK (stock_after = stock_before + quantity_change),
                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE SET NULL,
                FOREIGN KEY (sale_id) REFERENCES sales(id) ON DELETE SET NULL,
                FOREIGN KEY (purchase_id) REFERENCES purchases(id) ON DELETE SET NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO inventory_movements_new (
                id, product_id, product_sku, product_name, sale_id, purchase_id,
                reason, quantity_change, stock_before, stock_after, note, created_at
            )
            SELECT
                id, product_id, product_sku, product_name, sale_id, NULL,
                reason, quantity_change, stock_before, stock_after, note, created_at
            FROM inventory_movements
            ORDER BY id ASC
            """
        )
        conn.execute("DROP TABLE inventory_movements")
        conn.execute("ALTER TABLE inventory_movements_new RENAME TO inventory_movements")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_movements_product_id ON inventory_movements(product_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_movements_purchase_id ON inventory_movements(purchase_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_movements_created_at ON inventory_movements(created_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_movements_reason ON inventory_movements(reason)"
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")

    fk_errors = conn.execute("PRAGMA foreign_key_check;").fetchall()
    if fk_errors:
        raise RuntimeError(f"Foreign key check failed after migration: {fk_errors!r}")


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
    conn.commit()
    _migrate_inventory_movements_for_purchases(conn)


def init_db(db_path: str | Path) -> None:
    """Create database tables, apply safe migrations, and ensure indexes exist."""
    conn = get_connection(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript(SCHEMA_SQL)
        _migrate_schema(conn)
        conn.executescript(INDEXES_SQL)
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


def get_currency_code(conn: sqlite3.Connection) -> str | None:
    """Return the persisted display currency code, or None if not explicitly set."""
    raw = get_setting(conn, CURRENCY_SETTING_KEY)
    if raw is None:
        return None
    normalized = raw.strip().upper()
    return normalized if normalized in SUPPORTED_CURRENCIES else None


def set_currency_code(conn: sqlite3.Connection, code: str) -> str:
    """Validate and persist the display currency code in the settings table."""
    normalized = str(code).strip().upper()
    if normalized not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Unsupported currency code: {code!r}")
    set_setting(conn, CURRENCY_SETTING_KEY, normalized)
    return normalized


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
    purchase_id: int | None = None,
    note: str = "",
) -> None:
    """Append an inventory movement row inside the caller's active transaction."""
    delta = int(quantity_change)
    if delta == 0:
        return
    conn.execute(
        """
        INSERT INTO inventory_movements (
            product_id, product_sku, product_name, sale_id, purchase_id,
            reason, quantity_change, stock_before, stock_after,
            note, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            product_id,
            product_sku.strip().upper(),
            product_name.strip(),
            sale_id,
            purchase_id,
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
    expected_stock: int | None = None,
) -> None:
    """Update an existing product and atomically log stock change if quantity changed.

    When ``expected_stock`` is provided, verifies that the current database stock
    still matches ``expected_stock`` inside the transaction so concurrent sales
    cannot be silently overwritten.
    """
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
        if expected_stock is not None and old_stock != int(expected_stock):
            raise StaleStockError(
                expected=int(expected_stock),
                current=old_stock,
                sku=str(existing["sku"]),
            )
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
        SELECT id, product_id, product_sku, product_name, sale_id, purchase_id,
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


# ---------------------------------------------------------------------------
# Suppliers & Purchases
# ---------------------------------------------------------------------------

def _purchase_note(prefix: str, purchase_id: int, reference_number: str) -> str:
    ref = reference_number.strip()
    if ref:
        return f"Purchase #{purchase_id} {prefix} (Ref: {ref})"
    return f"Purchase #{purchase_id} {prefix}"


def _calc_purchase_total(
    quantity: int,
    unit_cost: Decimal,
    extra_cost_per_unit: Decimal,
) -> Decimal:
    return round_money((round_money(unit_cost) + round_money(extra_cost_per_unit)) * int(quantity))


def list_suppliers(conn: sqlite3.Connection, search: str = "") -> list[dict[str, Any]]:
    """List suppliers with active/received purchase counts and Decimal spend totals."""
    term = search.strip()
    if term:
        like_term = f"%{term}%"
        rows = conn.execute(
            """
            SELECT id, name, contact_name, email, phone, notes, created_at, updated_at
            FROM suppliers
            WHERE name LIKE ? OR contact_name LIKE ? OR email LIKE ? OR phone LIKE ?
            ORDER BY name COLLATE NOCASE ASC
            """,
            (like_term, like_term, like_term, like_term),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT id, name, contact_name, email, phone, notes, created_at, updated_at
            FROM suppliers
            ORDER BY name COLLATE NOCASE ASC
            """
        ).fetchall()

    purchase_rows = conn.execute(
        "SELECT supplier_id, status, total_cost FROM purchases WHERE supplier_id IS NOT NULL"
    ).fetchall()

    stats: dict[int, dict[str, Any]] = {}
    for pr in purchase_rows:
        sid = int(pr["supplier_id"])
        bucket = stats.setdefault(
            sid,
            {"purchase_count": 0, "ordered_count": 0, "received_spend": Decimal("0.00")},
        )
        bucket["purchase_count"] += 1
        if pr["status"] == "ordered":
            bucket["ordered_count"] += 1
        elif pr["status"] == "received":
            bucket["received_spend"] += Decimal(str(pr["total_cost"]))

    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        s_stats = stats.get(int(item["id"]), {"purchase_count": 0, "ordered_count": 0, "received_spend": Decimal("0.00")})
        item["purchase_count"] = s_stats["purchase_count"]
        item["ordered_count"] = s_stats["ordered_count"]
        item["received_spend"] = round_money(s_stats["received_spend"])
        result.append(item)
    return result


def get_supplier(conn: sqlite3.Connection, supplier_id: int) -> dict[str, Any] | None:
    """Fetch a single supplier by ID."""
    row = conn.execute(
        """
        SELECT id, name, contact_name, email, phone, notes, created_at, updated_at
        FROM suppliers
        WHERE id = ?
        """,
        (int(supplier_id),),
    ).fetchone()
    return _row_to_dict(row)


def create_supplier(
    conn: sqlite3.Connection,
    *,
    name: str,
    contact_name: str = "",
    email: str = "",
    phone: str = "",
    notes: str = "",
) -> int:
    """Insert a new supplier and return its row ID."""
    now = _now_iso()
    clean_name = name.strip()
    try:
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO suppliers (
                    name, contact_name, email, phone, notes, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (clean_name, contact_name.strip(), email.strip(), phone.strip(), notes.strip(), now, now),
            )
            return int(cursor.lastrowid)
    except sqlite3.IntegrityError as exc:
        raise DuplicateSupplierError(f"A supplier named '{clean_name}' already exists.") from exc


def update_supplier(
    conn: sqlite3.Connection,
    supplier_id: int,
    *,
    name: str,
    contact_name: str = "",
    email: str = "",
    phone: str = "",
    notes: str = "",
) -> None:
    """Update an existing supplier record."""
    clean_name = name.strip()
    try:
        with conn:
            cursor = conn.execute(
                """
                UPDATE suppliers
                SET name = ?,
                    contact_name = ?,
                    email = ?,
                    phone = ?,
                    notes = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    clean_name,
                    contact_name.strip(),
                    email.strip(),
                    phone.strip(),
                    notes.strip(),
                    _now_iso(),
                    int(supplier_id),
                ),
            )
            if cursor.rowcount == 0:
                raise SupplierNotFoundError(f"Supplier {supplier_id} was not found.")
    except sqlite3.IntegrityError as exc:
        raise DuplicateSupplierError(f"A supplier named '{clean_name}' already exists.") from exc


def delete_supplier(conn: sqlite3.Connection, supplier_id: int) -> dict[str, Any]:
    """Delete a supplier while preserving historical purchase snapshots."""
    with conn:
        existing = get_supplier(conn, int(supplier_id))
        if existing is None:
            raise SupplierNotFoundError(f"Supplier {supplier_id} was not found.")
        conn.execute("DELETE FROM suppliers WHERE id = ?", (int(supplier_id),))
        return existing


def find_duplicate_purchases(
    conn: sqlite3.Connection,
    *,
    supplier_id: int,
    product_id: int,
    reference_number: str,
    purchase_date: date,
    exclude_id: int | None = None,
) -> list[dict[str, Any]]:
    """Find existing purchases matching supplier, product, non-empty ref #, and date."""
    ref = reference_number.strip()
    if not ref:
        return []

    params: list[Any] = [int(supplier_id), int(product_id), ref, purchase_date.isoformat()]
    exclude_sql = ""
    if exclude_id is not None:
        exclude_sql = "AND id != ?"
        params.append(int(exclude_id))

    rows = conn.execute(
        f"""
        SELECT id, supplier_name, product_sku, product_name, reference_number,
               quantity, total_cost, purchase_date, status
        FROM purchases
        WHERE supplier_id = ?
          AND product_id = ?
          AND reference_number = ? COLLATE NOCASE
          AND purchase_date = ?
          {exclude_sql}
        ORDER BY id DESC
        """,
        tuple(params),
    ).fetchall()
    return [dict(r) for r in rows]


def get_purchase(conn: sqlite3.Connection, purchase_id: int) -> dict[str, Any] | None:
    """Fetch a single purchase by ID."""
    row = conn.execute(
        """
        SELECT id, supplier_id, supplier_name, product_id, product_sku, product_name,
               reference_number, quantity, unit_cost, extra_cost_per_unit, total_cost,
               purchase_date, status, received_at, reversed_at, note, created_at, updated_at
        FROM purchases
        WHERE id = ?
        """,
        (int(purchase_id),),
    ).fetchone()
    return _row_to_dict(row)


def list_purchases(
    conn: sqlite3.Connection,
    *,
    supplier_id: int | None = None,
    product_id: int | None = None,
    status: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    search: str = "",
) -> list[dict[str, Any]]:
    """List purchases with parameterized filters ordered newest first."""
    clauses: list[str] = []
    params: list[Any] = []

    if supplier_id is not None:
        clauses.append("supplier_id = ?")
        params.append(int(supplier_id))
    if product_id is not None:
        clauses.append("product_id = ?")
        params.append(int(product_id))
    if status in {"ordered", "received", "reversed"}:
        clauses.append("status = ?")
        params.append(status)
    if start_date is not None:
        clauses.append("purchase_date >= ?")
        params.append(start_date.isoformat())
    if end_date is not None:
        clauses.append("purchase_date <= ?")
        params.append(end_date.isoformat())
    term = search.strip()
    if term:
        like_term = f"%{term}%"
        clauses.append(
            "(supplier_name LIKE ? OR product_sku LIKE ? OR product_name LIKE ? OR reference_number LIKE ? OR note LIKE ?)"
        )
        params.extend([like_term, like_term, like_term, like_term, like_term])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT id, supplier_id, supplier_name, product_id, product_sku, product_name,
               reference_number, quantity, unit_cost, extra_cost_per_unit, total_cost,
               purchase_date, status, received_at, reversed_at, note, created_at, updated_at
        FROM purchases
        {where_sql}
        ORDER BY purchase_date DESC, id DESC
        """,
        tuple(params),
    ).fetchall()
    return [dict(r) for r in rows]


def create_purchase(
    conn: sqlite3.Connection,
    *,
    supplier_id: int,
    product_id: int,
    quantity: int,
    unit_cost: Decimal,
    extra_cost_per_unit: Decimal,
    reference_number: str = "",
    purchase_date: date,
    note: str = "",
    receive_now: bool = False,
) -> int:
    """Create a purchase as 'ordered' (or atomically receive immediately if receive_now=True).

    Does NOT alter products.purchase_cost or products.extra_cost_per_unit.
    """
    qty = int(quantity)
    now = _now_iso()
    total_cost = _calc_purchase_total(qty, unit_cost, extra_cost_per_unit)
    clean_ref = reference_number.strip()
    clean_note = note.strip()

    conn.execute("BEGIN IMMEDIATE;")
    try:
        supplier = get_supplier(conn, int(supplier_id))
        if supplier is None:
            raise SupplierNotFoundError(f"Supplier {supplier_id} was not found.")

        product = get_product(conn, int(product_id))
        if product is None:
            raise ProductNotFoundError(f"Product {product_id} was not found.")

        status = "received" if receive_now else "ordered"
        received_at = now if receive_now else None

        cursor = conn.execute(
            """
            INSERT INTO purchases (
                supplier_id, supplier_name, product_id, product_sku, product_name,
                reference_number, quantity, unit_cost, extra_cost_per_unit, total_cost,
                purchase_date, status, received_at, reversed_at, note, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
            """,
            (
                int(supplier["id"]),
                str(supplier["name"]),
                int(product["id"]),
                str(product["sku"]),
                str(product["name"]),
                clean_ref,
                qty,
                _money_str(unit_cost),
                _money_str(extra_cost_per_unit),
                _money_str(total_cost),
                purchase_date.isoformat(),
                status,
                received_at,
                clean_note,
                now,
                now,
            ),
        )
        purchase_id = int(cursor.lastrowid)

        if receive_now:
            stock_before = int(product["stock_quantity"])
            stock_after = stock_before + qty
            conn.execute(
                "UPDATE products SET stock_quantity = ?, updated_at = ? WHERE id = ?",
                (stock_after, now, int(product["id"])),
            )
            _insert_movement(
                conn,
                product_id=int(product["id"]),
                product_sku=str(product["sku"]),
                product_name=str(product["name"]),
                purchase_id=purchase_id,
                reason="purchase_received",
                quantity_change=qty,
                stock_before=stock_before,
                stock_after=stock_after,
                note=_purchase_note("received", purchase_id, clean_ref),
                created_at=now,
            )

        conn.commit()
        return purchase_id
    except Exception:
        conn.rollback()
        raise


def update_purchase(
    conn: sqlite3.Connection,
    purchase_id: int,
    *,
    supplier_id: int,
    product_id: int,
    quantity: int,
    unit_cost: Decimal,
    extra_cost_per_unit: Decimal,
    reference_number: str = "",
    purchase_date: date,
    note: str = "",
) -> None:
    """Update an 'ordered' purchase only; received/reversed purchases cannot be edited."""
    qty = int(quantity)
    now = _now_iso()
    total_cost = _calc_purchase_total(qty, unit_cost, extra_cost_per_unit)

    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing = get_purchase(conn, int(purchase_id))
        if existing is None:
            raise PurchaseNotFoundError(f"Purchase {purchase_id} was not found.")
        if existing["status"] != "ordered":
            raise InvalidPurchaseStateError(
                f"Purchase #{purchase_id} is '{existing['status']}' and cannot be edited."
            )

        supplier = get_supplier(conn, int(supplier_id))
        if supplier is None:
            raise SupplierNotFoundError(f"Supplier {supplier_id} was not found.")

        product = get_product(conn, int(product_id))
        if product is None:
            raise ProductNotFoundError(f"Product {product_id} was not found.")

        cursor = conn.execute(
            """
            UPDATE purchases
            SET supplier_id = ?,
                supplier_name = ?,
                product_id = ?,
                product_sku = ?,
                product_name = ?,
                reference_number = ?,
                quantity = ?,
                unit_cost = ?,
                extra_cost_per_unit = ?,
                total_cost = ?,
                purchase_date = ?,
                note = ?,
                updated_at = ?
            WHERE id = ? AND status = 'ordered'
            """,
            (
                int(supplier["id"]),
                str(supplier["name"]),
                int(product["id"]),
                str(product["sku"]),
                str(product["name"]),
                reference_number.strip(),
                qty,
                _money_str(unit_cost),
                _money_str(extra_cost_per_unit),
                _money_str(total_cost),
                purchase_date.isoformat(),
                note.strip(),
                now,
                int(purchase_id),
            ),
        )
        if cursor.rowcount != 1:
            raise InvalidPurchaseStateError(
                f"Purchase #{purchase_id} is no longer in 'ordered' status."
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def delete_purchase(conn: sqlite3.Connection, purchase_id: int) -> dict[str, Any]:
    """Delete an 'ordered' purchase only (never deletes received/reversed history)."""
    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing = get_purchase(conn, int(purchase_id))
        if existing is None:
            raise PurchaseNotFoundError(f"Purchase {purchase_id} was not found.")
        if existing["status"] != "ordered":
            raise InvalidPurchaseStateError(
                f"Purchase #{purchase_id} is '{existing['status']}'. "
                "Received or reversed purchases cannot be deleted; use Reverse instead."
            )
        cursor = conn.execute(
            "DELETE FROM purchases WHERE id = ? AND status = 'ordered'",
            (int(purchase_id),),
        )
        if cursor.rowcount != 1:
            raise InvalidPurchaseStateError(
                f"Purchase #{purchase_id} is no longer in 'ordered' status."
            )
        conn.commit()
        return existing
    except Exception:
        conn.rollback()
        raise


def receive_purchase(conn: sqlite3.Connection, purchase_id: int) -> dict[str, Any]:
    """Atomically and idempotently mark an 'ordered' purchase as received and add stock."""
    now = _now_iso()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing = get_purchase(conn, int(purchase_id))
        if existing is None:
            raise PurchaseNotFoundError(f"Purchase {purchase_id} was not found.")

        cursor = conn.execute(
            """
            UPDATE purchases
            SET status = 'received',
                received_at = ?,
                updated_at = ?
            WHERE id = ? AND status = 'ordered'
            """,
            (now, now, int(purchase_id)),
        )
        if cursor.rowcount != 1:
            raise InvalidPurchaseStateError(
                f"Purchase #{purchase_id} has already been marked '{existing['status']}'."
            )

        if existing["product_id"] is None:
            raise ProductNotFoundError(
                f"Cannot receive Purchase #{purchase_id}: the product ({existing['product_sku']}) no longer exists."
            )

        product = get_product(conn, int(existing["product_id"]))
        if product is None:
            raise ProductNotFoundError(
                f"Cannot receive Purchase #{purchase_id}: the product ({existing['product_sku']}) no longer exists."
            )

        qty = int(existing["quantity"])
        stock_before = int(product["stock_quantity"])
        stock_after = stock_before + qty

        conn.execute(
            "UPDATE products SET stock_quantity = ?, updated_at = ? WHERE id = ?",
            (stock_after, now, int(product["id"])),
        )
        _insert_movement(
            conn,
            product_id=int(product["id"]),
            product_sku=str(product["sku"]),
            product_name=str(product["name"]),
            purchase_id=int(purchase_id),
            reason="purchase_received",
            quantity_change=qty,
            stock_before=stock_before,
            stock_after=stock_after,
            note=_purchase_note("received", int(purchase_id), str(existing["reference_number"])),
            created_at=now,
        )
        conn.commit()
        return {**existing, "status": "received", "received_at": now}
    except Exception:
        conn.rollback()
        raise


def reverse_purchase(conn: sqlite3.Connection, purchase_id: int) -> dict[str, Any]:
    """Reverse a received purchase without deleting its history; block if stock insufficient."""
    now = _now_iso()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        existing = get_purchase(conn, int(purchase_id))
        if existing is None:
            raise PurchaseNotFoundError(f"Purchase {purchase_id} was not found.")

        cursor = conn.execute(
            """
            UPDATE purchases
            SET status = 'reversed',
                reversed_at = ?,
                updated_at = ?
            WHERE id = ? AND status = 'received'
            """,
            (now, now, int(purchase_id)),
        )
        if cursor.rowcount != 1:
            raise InvalidPurchaseStateError(
                f"Purchase #{purchase_id} cannot be reversed from status '{existing['status']}'."
            )

        if existing["product_id"] is None:
            raise ProductNotFoundError(
                f"Cannot reverse Purchase #{purchase_id}: the product ({existing['product_sku']}) no longer exists."
            )

        product = get_product(conn, int(existing["product_id"]))
        if product is None:
            raise ProductNotFoundError(
                f"Cannot reverse Purchase #{purchase_id}: the product ({existing['product_sku']}) no longer exists."
            )

        qty = int(existing["quantity"])
        stock_before = int(product["stock_quantity"])
        dec = conn.execute(
            """
            UPDATE products
            SET stock_quantity = stock_quantity - ?,
                updated_at = ?
            WHERE id = ? AND stock_quantity >= ?
            """,
            (qty, now, int(product["id"]), qty),
        )
        if dec.rowcount != 1:
            raise InsufficientStockError(
                available=stock_before,
                requested=qty,
                sku=str(product["sku"]),
            )

        _insert_movement(
            conn,
            product_id=int(product["id"]),
            product_sku=str(product["sku"]),
            product_name=str(product["name"]),
            purchase_id=int(purchase_id),
            reason="purchase_reversed",
            quantity_change=-qty,
            stock_before=stock_before,
            stock_after=stock_before - qty,
            note=_purchase_note("reversed", int(purchase_id), str(existing["reference_number"])),
            created_at=now,
        )
        conn.commit()
        return {**existing, "status": "reversed", "reversed_at": now}
    except Exception:
        conn.rollback()
        raise


def clear_all_data(conn: sqlite3.Connection) -> None:
    """Remove all movements, purchases, sales, products, and suppliers."""
    with conn:
        conn.execute("DELETE FROM inventory_movements")
        conn.execute("DELETE FROM purchases")
        conn.execute("DELETE FROM sales")
        conn.execute("DELETE FROM products")
        conn.execute("DELETE FROM suppliers")
