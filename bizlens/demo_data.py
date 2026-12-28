"""Fictional retail/distributor demo dataset and safe loader for BizLens."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal

from bizlens.db import clear_all_data, count_records, create_product, record_sale


class DemoDataRefusedError(RuntimeError):
    """Raised when refusing to load demo data into a non-empty database."""


def load_demo_data(
    conn: sqlite3.Connection,
    *,
    reset: bool = False,
    today: date | None = None,
) -> tuple[int, int]:
    """Load fictional demo products and sales safely.

    Refuses to run on a non-empty database unless ``reset=True`` is passed
    explicitly so real user data is never silently overwritten or duplicated.
    """
    existing_products, existing_sales = count_records(conn)
    if (existing_products > 0 or existing_sales > 0) and not reset:
        raise DemoDataRefusedError(
            f"Database already contains {existing_products} product(s) and "
            f"{existing_sales} sale(s). Refusing to overwrite or duplicate data. "
            "Pass reset=True (--reset) only if you intend to replace all records."
        )

    if reset:
        clear_all_data(conn)

    ref = today or date.today()

    def d(days_ago: int) -> date:
        return ref - timedelta(days=days_ago)

    def ts(days_ago: int) -> str:
        return f"{(ref - timedelta(days=days_ago)).isoformat()}T09:00:00Z"

    # Fictional coffee & kitchenware distributor catalog covering every MVP insight case
    demo_products = [
        # High-margin active seller
        ("CF-BEANS-500", "RoastCraft House Beans 500g", "6.20", "16.50", "0.80", 48, 180),
        # Healthy margin, low stock warning
        ("KT-DRIP-01", "Ceramic Pour-Over Dripper", "9.50", "24.00", "1.50", 4, 150),
        # Healthy steady seller
        ("CF-FILTER-100", "Unbleached Paper Filters (100ct)", "2.10", "6.50", "0.40", 95, 160),
        # Low-margin product (< 15%)
        ("KT-KETTLE-1L", "Gooseneck Steel Kettle 1L", "26.00", "32.00", "2.50", 14, 140),
        # Loss-making priced product (selling below landed cost!)
        ("KT-SCALE-PRO", "Digital Espresso Scale (Clearance)", "18.00", "17.50", "2.00", 8, 120),
        # Stale stock (> 90 days since last sale)
        ("AC-APRON-NV", "Canvas Barista Apron (Navy)", "11.00", "26.00", "1.00", 16, 210),
        # Stale stock (> 120 days since last sale)
        ("AC-TUMBLER-RD", "Insulated Travel Tumbler (Red)", "7.50", "19.00", "1.00", 22, 240),
        # Never sold (no sales history)
        ("AC-SYRUP-HZ", "Hazelnut Artisan Syrup 750ml", "5.80", "13.50", "0.70", 18, 75),
        # Never sold older item
        ("KT-FRENCH-08", "Glass French Press 800ml", "12.00", "28.00", "1.50", 9, 130),
        # Zero-price promotional sample
        ("PM-SAMPLE-25", "Tasting Sachet Sample Pack 25g", "0.60", "0.00", "0.15", 40, 30),
    ]

    sku_to_id: dict[str, int] = {}
    for sku, name, p_cost, s_price, e_cost, qty, added_days_ago in demo_products:
        pid = create_product(
            conn,
            sku=sku,
            name=name,
            purchase_cost=Decimal(p_cost),
            selling_price=Decimal(s_price),
            extra_cost_per_unit=Decimal(e_cost),
            stock_quantity=qty,
            created_at=ts(added_days_ago),
        )
        sku_to_id[sku] = pid

    # Sales recorded with decrement_stock=False because demo stock values above
    # represent current remaining inventory on hand.
    demo_sales = [
        # Active profitable sales
        ("CF-BEANS-500", 14, "16.50", 4),
        ("CF-BEANS-500", 20, "15.50", 18),
        ("CF-BEANS-500", 10, "16.50", 35),
        ("CF-FILTER-100", 25, "6.50", 6),
        ("CF-FILTER-100", 18, "6.50", 29),
        ("KT-DRIP-01", 6, "24.00", 8),
        ("KT-DRIP-01", 4, "21.60", 40),
        # Low-margin sales + one discounted loss sale
        ("KT-KETTLE-1L", 3, "32.00", 11),
        ("KT-KETTLE-1L", 2, "27.00", 24),  # Below landed cost $28.50 -> loss!
        # Loss-making item sale
        ("KT-SCALE-PRO", 2, "17.50", 15),  # Below landed cost $20.00 -> loss!
        # Zero-price promotional giveaway
        ("PM-SAMPLE-25", 10, "0.00", 12),
        # Old sales that make these two products stale (> 90 days ago)
        ("AC-APRON-NV", 3, "26.00", 112),
        ("AC-TUMBLER-RD", 5, "19.00", 145),
    ]

    for sku, qty, price, days_ago in demo_sales:
        record_sale(
            conn,
            product_id=sku_to_id[sku],
            quantity=qty,
            actual_selling_price=Decimal(price),
            sale_date=d(days_ago),
            decrement_stock=False,
        )

    return len(demo_products), len(demo_sales)
