"""Pure business calculation functions for BizLens.

All monetary and percentage calculations use Python's ``Decimal`` with
explicit ``ROUND_HALF_UP`` rounding to prevent floating-point inaccuracies.
This module has zero Flask or SQLite dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
from typing import Any, Mapping, Sequence

MONEY_QUANT = Decimal("0.01")
PCT_QUANT = Decimal("0.01")
ZERO = Decimal("0.00")
HUNDRED = Decimal("100")


def to_decimal(value: Decimal | int | str) -> Decimal:
    """Convert an int, Decimal, or numeric string to a finite Decimal.

    Rejects booleans, floats (to prevent binary float drift), NaN, and Infinity.
    """
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid decimal value.")
    if isinstance(value, float):
        raise ValueError("Pass money values as Decimal, int, or str, not float.")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        text = str(value).strip()
        if not text:
            raise ValueError("Empty value is not a valid number.")
        try:
            result = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal value: {value!r}") from exc
    else:
        raise ValueError(f"Unsupported value type: {type(value).__name__}")

    if not result.is_finite():
        raise ValueError("Value must be finite (NaN/Infinity are not allowed).")
    return result


def round_money(value: Decimal) -> Decimal:
    """Round a Decimal to 2 decimal places using half-up rounding."""
    return to_decimal(value).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def round_pct(value: Decimal) -> Decimal:
    """Round a percentage Decimal to 2 decimal places using half-up rounding."""
    return to_decimal(value).quantize(PCT_QUANT, rounding=ROUND_HALF_UP)


def format_money(value: Decimal | str | int, symbol: str = "$") -> str:
    """Format a monetary Decimal with thousands separators and 2 decimals."""
    amount = round_money(to_decimal(value))
    if amount < 0:
        return f"-{symbol}{abs(amount):,.2f}"
    return f"{symbol}{amount:,.2f}"


def calculate_unit_cost(purchase_cost: Decimal, extra_cost_per_unit: Decimal) -> Decimal:
    """Landed unit cost = purchase cost + extra cost per unit."""
    return round_money(to_decimal(purchase_cost) + to_decimal(extra_cost_per_unit))


def calculate_gross_profit(selling_price: Decimal, unit_cost: Decimal) -> Decimal:
    """Unit gross profit = selling price - landed unit cost."""
    return round_money(to_decimal(selling_price) - to_decimal(unit_cost))


def calculate_margin_pct(revenue: Decimal, gross_profit: Decimal) -> Decimal | None:
    """Gross profit margin (%) = (gross profit / revenue) * 100.

    Returns ``None`` when revenue is zero to avoid division by zero.
    """
    rev = to_decimal(revenue)
    profit = to_decimal(gross_profit)
    if rev == 0:
        return None
    return round_pct((profit / rev) * HUNDRED)


@dataclass(frozen=True)
class ProductMetrics:
    """Computed unit-level and stock-level metrics for a single product."""

    unit_cost: Decimal
    unit_profit: Decimal
    margin_pct: Decimal | None
    inventory_cost_value: Decimal
    inventory_retail_value: Decimal
    potential_profit: Decimal
    is_loss_making: bool
    is_zero_price: bool


def calculate_product_metrics(
    purchase_cost: Decimal,
    selling_price: Decimal,
    extra_cost_per_unit: Decimal,
    stock_quantity: int,
) -> ProductMetrics:
    """Compute unit profitability and current inventory value for a product."""
    p_cost = round_money(to_decimal(purchase_cost))
    s_price = round_money(to_decimal(selling_price))
    e_cost = round_money(to_decimal(extra_cost_per_unit))
    qty = int(stock_quantity)

    unit_cost = calculate_unit_cost(p_cost, e_cost)
    unit_profit = calculate_gross_profit(s_price, unit_cost)
    margin_pct = calculate_margin_pct(s_price, unit_profit)

    inventory_cost_value = round_money(unit_cost * qty)
    inventory_retail_value = round_money(s_price * qty)
    potential_profit = round_money(inventory_retail_value - inventory_cost_value)

    return ProductMetrics(
        unit_cost=unit_cost,
        unit_profit=unit_profit,
        margin_pct=margin_pct,
        inventory_cost_value=inventory_cost_value,
        inventory_retail_value=inventory_retail_value,
        potential_profit=potential_profit,
        is_loss_making=unit_profit < ZERO,
        is_zero_price=s_price == ZERO,
    )


@dataclass(frozen=True)
class SaleMetrics:
    """Computed totals for a single recorded sale line."""

    unit_cost: Decimal
    revenue: Decimal
    total_cost: Decimal
    gross_profit: Decimal
    margin_pct: Decimal | None
    is_loss_making: bool
    is_zero_price: bool


def calculate_sale_metrics(
    quantity: int,
    actual_selling_price: Decimal,
    unit_purchase_cost: Decimal,
    unit_extra_cost: Decimal,
) -> SaleMetrics:
    """Compute revenue, cost, gross profit, and margin for a sale record."""
    qty = int(quantity)
    s_price = round_money(to_decimal(actual_selling_price))
    unit_cost = calculate_unit_cost(unit_purchase_cost, unit_extra_cost)

    revenue = round_money(s_price * qty)
    total_cost = round_money(unit_cost * qty)
    gross_profit = round_money(revenue - total_cost)
    margin_pct = calculate_margin_pct(revenue, gross_profit)

    return SaleMetrics(
        unit_cost=unit_cost,
        revenue=revenue,
        total_cost=total_cost,
        gross_profit=gross_profit,
        margin_pct=margin_pct,
        is_loss_making=gross_profit < ZERO,
        is_zero_price=s_price == ZERO,
    )


@dataclass(frozen=True)
class DashboardSummary:
    """Aggregate KPIs shown on the main dashboard."""

    total_revenue: Decimal
    total_cogs: Decimal
    total_gross_profit: Decimal
    gross_margin_pct: Decimal | None
    inventory_value: Decimal
    inventory_retail_value: Decimal
    potential_inventory_profit: Decimal
    total_units_sold: int
    total_stock_units: int
    product_count: int
    sales_count: int
    loss_sale_count: int


def calculate_dashboard_summary(
    products: Sequence[Mapping[str, Any]],
    sales: Sequence[Mapping[str, Any]],
) -> DashboardSummary:
    """Aggregate dashboard KPIs purely in Decimal from product and sale rows."""
    inventory_value = ZERO
    inventory_retail_value = ZERO
    total_stock_units = 0

    for prod in products:
        qty = int(prod["stock_quantity"])
        metrics = calculate_product_metrics(
            purchase_cost=to_decimal(prod["purchase_cost"]),
            selling_price=to_decimal(prod["selling_price"]),
            extra_cost_per_unit=to_decimal(prod["extra_cost_per_unit"]),
            stock_quantity=qty,
        )
        inventory_value += metrics.inventory_cost_value
        inventory_retail_value += metrics.inventory_retail_value
        total_stock_units += qty

    total_revenue = ZERO
    total_cogs = ZERO
    total_units_sold = 0
    loss_sale_count = 0

    for sale in sales:
        qty = int(sale["quantity"])
        metrics = calculate_sale_metrics(
            quantity=qty,
            actual_selling_price=to_decimal(sale["actual_selling_price"]),
            unit_purchase_cost=to_decimal(sale["unit_purchase_cost"]),
            unit_extra_cost=to_decimal(sale["unit_extra_cost"]),
        )
        total_revenue += metrics.revenue
        total_cogs += metrics.total_cost
        total_units_sold += qty
        if metrics.is_loss_making:
            loss_sale_count += 1

    total_revenue = round_money(total_revenue)
    total_cogs = round_money(total_cogs)
    total_gross_profit = round_money(total_revenue - total_cogs)
    inventory_value = round_money(inventory_value)
    inventory_retail_value = round_money(inventory_retail_value)
    potential_inventory_profit = round_money(inventory_retail_value - inventory_value)

    return DashboardSummary(
        total_revenue=total_revenue,
        total_cogs=total_cogs,
        total_gross_profit=total_gross_profit,
        gross_margin_pct=calculate_margin_pct(total_revenue, total_gross_profit),
        inventory_value=inventory_value,
        inventory_retail_value=inventory_retail_value,
        potential_inventory_profit=potential_inventory_profit,
        total_units_sold=total_units_sold,
        total_stock_units=total_stock_units,
        product_count=len(products),
        sales_count=len(sales),
        loss_sale_count=loss_sale_count,
    )


@dataclass(frozen=True)
class DiscountSimulationResult:
    """Before-and-after profit comparison for a proposed discount."""

    selling_price: Decimal
    unit_cost: Decimal
    discount_type: str
    discount_value: Decimal
    discount_amount_per_unit: Decimal
    effective_discount_pct: Decimal | None
    discounted_price: Decimal
    quantity: int
    unit_profit_before: Decimal
    margin_before_pct: Decimal | None
    total_profit_before: Decimal
    unit_profit_after: Decimal
    margin_after_pct: Decimal | None
    total_profit_after: Decimal
    profit_delta: Decimal
    status: str  # "profitable", "break_even", or "loss"
    max_safe_discount_amount: Decimal
    max_safe_discount_pct: Decimal | None
    units_needed_for_same_profit: int | None


def simulate_discount(
    purchase_cost: Decimal,
    selling_price: Decimal,
    extra_cost_per_unit: Decimal,
    discount_type: str,
    discount_value: Decimal,
    quantity: int = 1,
) -> DiscountSimulationResult:
    """Simulate unit and total profit before and after a percentage or fixed discount."""
    p_cost = round_money(to_decimal(purchase_cost))
    s_price = round_money(to_decimal(selling_price))
    e_cost = round_money(to_decimal(extra_cost_per_unit))
    d_value = to_decimal(discount_value)
    qty = int(quantity)

    if qty <= 0:
        raise ValueError("Simulation quantity must be at least 1.")
    if p_cost < ZERO or s_price < ZERO or e_cost < ZERO:
        raise ValueError("Costs and selling price cannot be negative.")
    if d_value < ZERO:
        raise ValueError("Discount value cannot be negative.")

    unit_cost = calculate_unit_cost(p_cost, e_cost)

    if discount_type == "percent":
        if d_value > HUNDRED:
            raise ValueError("Percentage discount cannot exceed 100%.")
        discount_amount = round_money((s_price * d_value) / HUNDRED)
        discounted_price = round_money(s_price - discount_amount)
    elif discount_type == "amount":
        discount_amount = round_money(d_value)
        if discount_amount > s_price:
            raise ValueError("Fixed discount amount cannot exceed the selling price.")
        discounted_price = round_money(s_price - discount_amount)
    else:
        raise ValueError("Discount type must be 'percent' or 'amount'.")

    effective_discount_pct = (
        round_pct((discount_amount / s_price) * HUNDRED) if s_price > ZERO else None
    )

    unit_profit_before = calculate_gross_profit(s_price, unit_cost)
    margin_before_pct = calculate_margin_pct(s_price, unit_profit_before)
    total_profit_before = round_money(unit_profit_before * qty)

    unit_profit_after = calculate_gross_profit(discounted_price, unit_cost)
    margin_after_pct = calculate_margin_pct(discounted_price, unit_profit_after)
    total_profit_after = round_money(unit_profit_after * qty)
    profit_delta = round_money(total_profit_after - total_profit_before)

    if unit_profit_after < ZERO:
        status = "loss"
    elif unit_profit_after == ZERO:
        status = "break_even"
    else:
        status = "profitable"

    max_safe_discount_amount = max(ZERO, round_money(s_price - unit_cost))
    max_safe_discount_pct = (
        round_pct((max_safe_discount_amount / s_price) * HUNDRED)
        if s_price > ZERO
        else None
    )

    units_needed: int | None = None
    if unit_profit_before > ZERO and unit_profit_after > ZERO:
        needed = (total_profit_before / unit_profit_after).to_integral_value(
            rounding=ROUND_CEILING
        )
        units_needed = int(needed)

    return DiscountSimulationResult(
        selling_price=s_price,
        unit_cost=unit_cost,
        discount_type=discount_type,
        discount_value=round_pct(d_value) if discount_type == "percent" else round_money(d_value),
        discount_amount_per_unit=discount_amount,
        effective_discount_pct=effective_discount_pct,
        discounted_price=discounted_price,
        quantity=qty,
        unit_profit_before=unit_profit_before,
        margin_before_pct=margin_before_pct,
        total_profit_before=total_profit_before,
        unit_profit_after=unit_profit_after,
        margin_after_pct=margin_after_pct,
        total_profit_after=total_profit_after,
        profit_delta=profit_delta,
        status=status,
        max_safe_discount_amount=max_safe_discount_amount,
        max_safe_discount_pct=max_safe_discount_pct,
        units_needed_for_same_profit=units_needed,
    )


@dataclass(frozen=True)
class DeadStockItem:
    """A stocked product flagged as dead stock or having no sales history."""

    product_id: int
    sku: str
    name: str
    stock_quantity: int
    unit_cost: Decimal
    tied_up_value: Decimal
    category: str  # "no_sales_history" or "stale_stock"
    last_sale_date: date | None
    days_since_last_sale: int | None
    added_date: date | None
    days_since_added: int | None


@dataclass(frozen=True)
class DeadStockReport:
    """Complete dead stock evaluation result."""

    threshold_days: int
    as_of: date
    cutoff_date: date
    no_sales_items: list[DeadStockItem]
    stale_items: list[DeadStockItem]
    total_flagged_count: int
    total_tied_up_value: Decimal
    no_sales_tied_up_value: Decimal
    stale_tied_up_value: Decimal


def parse_iso_date(value: date | str | None) -> date | None:
    """Parse an ISO date (or datetime prefix YYYY-MM-DD) safely."""
    if value is None:
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    return date.fromisoformat(text[:10])


def analyze_dead_stock(
    products_with_last_sale: Sequence[Mapping[str, Any]],
    threshold_days: int,
    as_of: date | None = None,
) -> DeadStockReport:
    """Classify stocked products into 'no_sales_history' and 'stale_stock'.

    Only products with ``stock_quantity > 0`` are considered.
    A product with sales is flagged as ``stale_stock`` when its last sale date
    is on or before ``as_of - timedelta(days=threshold_days)`` (i.e., zero sales
    in the last ``threshold_days`` days, inclusive of the boundary).
    """
    if threshold_days <= 0:
        raise ValueError("Dead stock threshold must be a positive number of days.")

    ref_date = as_of or date.today()
    cutoff_date = ref_date - timedelta(days=threshold_days)

    no_sales_items: list[DeadStockItem] = []
    stale_items: list[DeadStockItem] = []

    for row in products_with_last_sale:
        qty = int(row["stock_quantity"])
        if qty <= 0:
            continue

        unit_cost = calculate_unit_cost(
            to_decimal(row["purchase_cost"]),
            to_decimal(row["extra_cost_per_unit"]),
        )
        tied_up_value = round_money(unit_cost * qty)
        last_sale = parse_iso_date(row.get("last_sale_date"))
        added_date = parse_iso_date(row.get("created_at"))
        days_since_added = (
            max(0, (ref_date - added_date).days) if added_date is not None else None
        )

        if last_sale is None:
            no_sales_items.append(
                DeadStockItem(
                    product_id=int(row["id"]),
                    sku=str(row["sku"]),
                    name=str(row["name"]),
                    stock_quantity=qty,
                    unit_cost=unit_cost,
                    tied_up_value=tied_up_value,
                    category="no_sales_history",
                    last_sale_date=None,
                    days_since_last_sale=None,
                    added_date=added_date,
                    days_since_added=days_since_added,
                )
            )
        elif last_sale <= cutoff_date:
            days_idle = (ref_date - last_sale).days
            stale_items.append(
                DeadStockItem(
                    product_id=int(row["id"]),
                    sku=str(row["sku"]),
                    name=str(row["name"]),
                    stock_quantity=qty,
                    unit_cost=unit_cost,
                    tied_up_value=tied_up_value,
                    category="stale_stock",
                    last_sale_date=last_sale,
                    days_since_last_sale=days_idle,
                    added_date=added_date,
                    days_since_added=days_since_added,
                )
            )

    no_sales_items.sort(key=lambda item: (-item.tied_up_value, item.sku.lower()))
    stale_items.sort(key=lambda item: (-(item.days_since_last_sale or 0), -item.tied_up_value))

    no_sales_total = round_money(sum((i.tied_up_value for i in no_sales_items), ZERO))
    stale_total = round_money(sum((i.tied_up_value for i in stale_items), ZERO))

    return DeadStockReport(
        threshold_days=threshold_days,
        as_of=ref_date,
        cutoff_date=cutoff_date,
        no_sales_items=no_sales_items,
        stale_items=stale_items,
        total_flagged_count=len(no_sales_items) + len(stale_items),
        total_tied_up_value=round_money(no_sales_total + stale_total),
        no_sales_tied_up_value=no_sales_total,
        stale_tied_up_value=stale_total,
    )


MONTH_NAMES = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
MAX_GAP_FILL_MONTHS = 36


@dataclass(frozen=True)
class TopProductMetric:
    """Aggregated sales performance for a single product SKU."""

    sku: str
    name: str
    units_sold: int
    order_count: int
    revenue: Decimal
    total_cost: Decimal
    gross_profit: Decimal
    margin_pct: Decimal | None


@dataclass(frozen=True)
class MonthlySalesPoint:
    """Monthly rollup for trend visualization and tabular breakdown."""

    month: str  # YYYY-MM
    label: str  # e.g. Dec 2026
    order_count: int
    units_sold: int
    revenue: Decimal
    total_cost: Decimal
    gross_profit: Decimal
    margin_pct: Decimal | None


@dataclass(frozen=True)
class SalesDashboardMetrics:
    """Computed metrics for the Sales Dashboard from recorded sales."""

    total_revenue: Decimal
    total_cogs: Decimal
    total_profit: Decimal
    gross_margin_pct: Decimal | None
    total_orders: int
    total_units_sold: int
    average_order_value: Decimal | None
    loss_order_count: int
    top_products: list[TopProductMetric]
    monthly_trend: list[MonthlySalesPoint]


def _month_label(ym: str) -> str:
    year_str, month_str = ym.split("-")
    month_idx = int(month_str)
    if 1 <= month_idx <= 12:
        return f"{MONTH_NAMES[month_idx]} {year_str}"
    return ym


def _iter_month_keys(start_ym: str, end_ym: str) -> list[str]:
    sy, sm = int(start_ym[:4]), int(start_ym[5:7])
    ey, em = int(end_ym[:4]), int(end_ym[5:7])
    span = (ey - sy) * 12 + (em - sm) + 1
    if span <= 0 or span > MAX_GAP_FILL_MONTHS:
        return []
    keys: list[str] = []
    y, m = sy, sm
    for _ in range(span):
        keys.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return keys


def calculate_sales_dashboard(
    sales: Sequence[Mapping[str, Any]],
    *,
    top_n: int = 5,
) -> SalesDashboardMetrics:
    """Calculate revenue, profit, orders, top products, and monthly trend from sales rows.

    Every metric is computed in exact ``Decimal`` using the recorded cost snapshot
    on each sale row.
    """
    if not sales:
        return SalesDashboardMetrics(
            total_revenue=ZERO,
            total_cogs=ZERO,
            total_profit=ZERO,
            gross_margin_pct=None,
            total_orders=0,
            total_units_sold=0,
            average_order_value=None,
            loss_order_count=0,
            top_products=[],
            monthly_trend=[],
        )

    total_revenue = ZERO
    total_cogs = ZERO
    total_units_sold = 0
    loss_order_count = 0

    product_buckets: dict[str, dict[str, Any]] = {}
    month_buckets: dict[str, dict[str, Any]] = {}

    for sale in sales:
        qty = int(sale["quantity"])
        metrics = calculate_sale_metrics(
            quantity=qty,
            actual_selling_price=to_decimal(sale["actual_selling_price"]),
            unit_purchase_cost=to_decimal(sale["unit_purchase_cost"]),
            unit_extra_cost=to_decimal(sale["unit_extra_cost"]),
        )
        total_revenue += metrics.revenue
        total_cogs += metrics.total_cost
        total_units_sold += qty
        if metrics.is_loss_making:
            loss_order_count += 1

        sku = str(sale["product_sku"]).strip().upper()
        name = str(sale["product_name"]).strip()
        p_bucket = product_buckets.get(sku)
        if p_bucket is None:
            product_buckets[sku] = {
                "sku": sku,
                "name": name,
                "units_sold": qty,
                "order_count": 1,
                "revenue": metrics.revenue,
                "total_cost": metrics.total_cost,
            }
        else:
            p_bucket["units_sold"] += qty
            p_bucket["order_count"] += 1
            p_bucket["revenue"] += metrics.revenue
            p_bucket["total_cost"] += metrics.total_cost

        sale_date_str = str(sale["sale_date"]).strip()
        ym = sale_date_str[:7]
        m_bucket = month_buckets.get(ym)
        if m_bucket is None:
            month_buckets[ym] = {
                "order_count": 1,
                "units_sold": qty,
                "revenue": metrics.revenue,
                "total_cost": metrics.total_cost,
            }
        else:
            m_bucket["order_count"] += 1
            m_bucket["units_sold"] += qty
            m_bucket["revenue"] += metrics.revenue
            m_bucket["total_cost"] += metrics.total_cost

    total_revenue = round_money(total_revenue)
    total_cogs = round_money(total_cogs)
    total_profit = round_money(total_revenue - total_cogs)
    total_orders = len(sales)
    avg_order_value = round_money(total_revenue / total_orders) if total_orders > 0 else None

    top_products: list[TopProductMetric] = []
    for p_data in product_buckets.values():
        p_rev = round_money(p_data["revenue"])
        p_cost = round_money(p_data["total_cost"])
        p_profit = round_money(p_rev - p_cost)
        top_products.append(
            TopProductMetric(
                sku=p_data["sku"],
                name=p_data["name"],
                units_sold=int(p_data["units_sold"]),
                order_count=int(p_data["order_count"]),
                revenue=p_rev,
                total_cost=p_cost,
                gross_profit=p_profit,
                margin_pct=calculate_margin_pct(p_rev, p_profit),
            )
        )
    top_products.sort(key=lambda item: (-item.revenue, -item.units_sold, item.sku))
    top_products = top_products[: max(0, top_n)]

    sorted_months = sorted(month_buckets.keys())
    filled_months = _iter_month_keys(sorted_months[0], sorted_months[-1]) or sorted_months

    monthly_trend: list[MonthlySalesPoint] = []
    for ym in filled_months:
        m_data = month_buckets.get(ym)
        if m_data is None:
            monthly_trend.append(
                MonthlySalesPoint(
                    month=ym,
                    label=_month_label(ym),
                    order_count=0,
                    units_sold=0,
                    revenue=ZERO,
                    total_cost=ZERO,
                    gross_profit=ZERO,
                    margin_pct=None,
                )
            )
        else:
            m_rev = round_money(m_data["revenue"])
            m_cost = round_money(m_data["total_cost"])
            m_profit = round_money(m_rev - m_cost)
            monthly_trend.append(
                MonthlySalesPoint(
                    month=ym,
                    label=_month_label(ym),
                    order_count=int(m_data["order_count"]),
                    units_sold=int(m_data["units_sold"]),
                    revenue=m_rev,
                    total_cost=m_cost,
                    gross_profit=m_profit,
                    margin_pct=calculate_margin_pct(m_rev, m_profit),
                )
            )

    return SalesDashboardMetrics(
        total_revenue=total_revenue,
        total_cogs=total_cogs,
        total_profit=total_profit,
        gross_margin_pct=calculate_margin_pct(total_revenue, total_profit),
        total_orders=total_orders,
        total_units_sold=total_units_sold,
        average_order_value=avg_order_value,
        loss_order_count=loss_order_count,
        top_products=top_products,
        monthly_trend=monthly_trend,
    )


@dataclass(frozen=True)
class StockAlertItem:
    """Stock alert evaluation for a single product.

    ``reorder_level`` is strictly an alert trigger (not a restock target):
    - ``None`` uses ``default_threshold``
    - ``0`` disables low-stock alerts while still triggering ``out_of_stock``
    - ``>= 1`` sets a custom per-product low-stock trigger
    """

    product_id: int
    sku: str
    name: str
    stock_quantity: int
    custom_reorder_level: int | None
    effective_threshold: int
    threshold_source: str  # "custom" or "default"
    status: str  # "out_of_stock", "low_stock", or "healthy"
    unit_cost: Decimal
    unit_profit: Decimal
    last_sale_date: date | None
    sale_count: int
    is_dead_stock: bool


@dataclass(frozen=True)
class StockAlertReport:
    """Summary and per-product alert classification for inventory levels."""

    default_threshold: int
    items: list[StockAlertItem]
    out_of_stock_count: int
    low_stock_count: int
    healthy_count: int
    total_alert_count: int


def classify_stock_status(
    stock_quantity: int,
    custom_reorder_level: int | None,
    default_threshold: int,
) -> tuple[str, int, str]:
    """Return (status, effective_threshold, threshold_source) for a product."""
    qty = int(stock_quantity)
    if custom_reorder_level is None:
        effective = int(default_threshold)
        source = "default"
    else:
        effective = int(custom_reorder_level)
        source = "custom"

    if qty <= 0:
        return "out_of_stock", effective, source
    if effective > 0 and qty <= effective:
        return "low_stock", effective, source
    return "healthy", effective, source


def calculate_stock_alerts(
    products_with_last_sale: Sequence[Mapping[str, Any]],
    default_threshold: int,
    dead_stock_ids: set[int] | None = None,
) -> StockAlertReport:
    """Evaluate out-of-stock and low-stock alert triggers across all products."""
    if default_threshold < 0:
        raise ValueError("Default low-stock threshold cannot be negative.")

    dead_ids = dead_stock_ids or set()
    items: list[StockAlertItem] = []
    out_count = 0
    low_count = 0
    healthy_count = 0

    for row in products_with_last_sale:
        qty = int(row["stock_quantity"])
        raw_rl = row.get("reorder_level")
        custom_rl = None if raw_rl is None else int(raw_rl)

        status, effective, source = classify_stock_status(qty, custom_rl, default_threshold)
        if status == "out_of_stock":
            out_count += 1
        elif status == "low_stock":
            low_count += 1
        else:
            healthy_count += 1

        unit_cost = calculate_unit_cost(
            to_decimal(row["purchase_cost"]),
            to_decimal(row["extra_cost_per_unit"]),
        )
        unit_profit = calculate_gross_profit(to_decimal(row["selling_price"]), unit_cost)
        pid = int(row["id"])

        items.append(
            StockAlertItem(
                product_id=pid,
                sku=str(row["sku"]),
                name=str(row["name"]),
                stock_quantity=qty,
                custom_reorder_level=custom_rl,
                effective_threshold=effective,
                threshold_source=source,
                status=status,
                unit_cost=unit_cost,
                unit_profit=unit_profit,
                last_sale_date=parse_iso_date(row.get("last_sale_date")),
                sale_count=int(row.get("sale_count", 0)),
                is_dead_stock=(pid in dead_ids),
            )
        )

    status_rank = {"out_of_stock": 0, "low_stock": 1, "healthy": 2}
    items.sort(key=lambda i: (status_rank[i.status], i.stock_quantity, i.sku.lower()))

    return StockAlertReport(
        default_threshold=int(default_threshold),
        items=items,
        out_of_stock_count=out_count,
        low_stock_count=low_count,
        healthy_count=healthy_count,
        total_alert_count=out_count + low_count,
    )
