"""Explainable business insights builder for BizLens.

Every alert includes the exact calculation formula and the underlying product
or sales records so small retailers can verify every finding directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Sequence

from bizlens.calculations import (
    DeadStockReport,
    StockAlertReport,
    ZERO,
    calculate_product_metrics,
    calculate_sale_metrics,
    classify_stock_status,
    format_money,
    round_money,
    to_decimal,
)
from bizlens.config import LOW_MARGIN_THRESHOLD_PCT, LOW_STOCK_THRESHOLD

LOW_MARGIN_LIMIT = Decimal(LOW_MARGIN_THRESHOLD_PCT)
HIGH_MARGIN_LIMIT = Decimal("40.00")

SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


@dataclass(frozen=True)
class InsightAlert:
    """A single explainable alert backed by formulas and source records."""

    category: str
    severity: str  # "critical", "warning", "info"
    title: str
    summary: str
    formula: str
    recommendation: str
    evidence: list[dict[str, str]]


def build_insights(
    products_with_last_sale: Sequence[dict[str, Any]],
    sales: Sequence[dict[str, Any]],
    dead_stock_report: DeadStockReport,
    *,
    currency_symbol: str = "$",
    as_of: date | None = None,
    default_low_stock_threshold: int = LOW_STOCK_THRESHOLD,
    stock_alert_report: StockAlertReport | None = None,
) -> list[InsightAlert]:
    """Generate deterministic, explainable alerts from current business data."""
    alerts: list[InsightAlert] = []
    sym = currency_symbol

    loss_products: list[tuple[dict[str, Any], Any]] = []
    zero_price_products: list[tuple[dict[str, Any], Any]] = []
    low_margin_products: list[tuple[dict[str, Any], Any]] = []
    high_margin_products: list[tuple[dict[str, Any], Any]] = []
    out_of_stock_items: list[tuple[dict[str, Any], Any]] = []
    low_stock_active: list[tuple[dict[str, Any], Any, int, str]] = []

    dead_ids = {i.product_id for i in dead_stock_report.no_sales_items} | {
        i.product_id for i in dead_stock_report.stale_items
    }
    threshold_default = (
        stock_alert_report.default_threshold
        if stock_alert_report is not None
        else int(default_low_stock_threshold)
    )

    for prod in products_with_last_sale:
        metrics = calculate_product_metrics(
            purchase_cost=to_decimal(prod["purchase_cost"]),
            selling_price=to_decimal(prod["selling_price"]),
            extra_cost_per_unit=to_decimal(prod["extra_cost_per_unit"]),
            stock_quantity=int(prod["stock_quantity"]),
        )
        qty = int(prod["stock_quantity"])
        sale_count = int(prod.get("sale_count", 0))
        raw_rl = prod.get("reorder_level")
        custom_rl = None if raw_rl is None else int(raw_rl)
        stock_status, effective_threshold, threshold_source = classify_stock_status(
            qty, custom_rl, threshold_default
        )

        if metrics.is_zero_price:
            zero_price_products.append((prod, metrics))
        elif metrics.is_loss_making:
            loss_products.append((prod, metrics))
        elif metrics.margin_pct is not None and metrics.margin_pct < LOW_MARGIN_LIMIT:
            low_margin_products.append((prod, metrics))
        elif (
            metrics.margin_pct is not None
            and metrics.margin_pct >= HIGH_MARGIN_LIMIT
            and sale_count > 0
        ):
            high_margin_products.append((prod, metrics))

        if stock_status == "out_of_stock":
            out_of_stock_items.append((prod, metrics))
        elif stock_status == "low_stock" and sale_count > 0 and int(prod["id"]) not in dead_ids:
            low_stock_active.append((prod, metrics, effective_threshold, threshold_source))

    # 1. Products priced below landed cost (excluding zero-price items)
    for prod, m in loss_products:
        p_cost = format_money(prod["purchase_cost"], sym)
        e_cost = format_money(prod["extra_cost_per_unit"], sym)
        s_price = format_money(prod["selling_price"], sym)
        u_cost = format_money(m.unit_cost, sym)
        u_loss = format_money(abs(m.unit_profit), sym)
        margin_txt = f"{m.margin_pct:.2f}%" if m.margin_pct is not None else "N/A"
        alerts.append(
            InsightAlert(
                category="loss_maker",
                severity="critical",
                title=f"Loss-making product price: {prod['name']} ({prod['sku']})",
                summary=(
                    f"Every unit sold at {s_price} loses {u_loss} because landed unit cost "
                    f"is {u_cost}."
                ),
                formula=(
                    f"Unit profit = {s_price} - ({p_cost} + {e_cost}) = "
                    f"{format_money(m.unit_profit, sym)} ({margin_txt} margin)"
                ),
                recommendation=(
                    f"Raise the selling price above {u_cost}, or reduce purchase/extra costs "
                    "before promoting this item."
                ),
                evidence=[
                    {
                        "Record": f"Product #{prod['id']} ({prod['sku']})",
                        "Name": str(prod["name"]),
                        "Landed Cost": u_cost,
                        "Selling Price": s_price,
                        "Unit Profit": format_money(m.unit_profit, sym),
                        "Stock": f"{int(prod['stock_quantity'])} units",
                    }
                ],
            )
        )

    # 2. Zero-price products (giveaways / missing prices)
    if zero_price_products:
        evidence = [
            {
                "Record": f"Product #{p['id']} ({p['sku']})",
                "Name": str(p["name"]),
                "Landed Cost": format_money(m.unit_cost, sym),
                "Selling Price": format_money(0, sym),
                "Stock": f"{int(p['stock_quantity'])} units",
            }
            for p, m in zero_price_products
        ]
        alerts.append(
            InsightAlert(
                category="zero_price_product",
                severity="warning",
                title=f"{len(zero_price_products)} product(s) have a zero selling price",
                summary=(
                    "Products priced at zero have an undefined profit margin (N/A) and incur "
                    "a loss equal to their landed cost whenever given away."
                ),
                formula="Margin = (Selling Price - Landed Cost) / Selling Price -> undefined when Selling Price = 0",
                recommendation=(
                    "Confirm whether these are intentional promotional samples; otherwise "
                    "set a valid selling price."
                ),
                evidence=evidence,
            )
        )

    # 3. Recorded sales that lost money
    loss_sales: list[tuple[dict[str, Any], Any]] = []
    total_loss_amount = ZERO
    for sale in sales:
        sm = calculate_sale_metrics(
            quantity=int(sale["quantity"]),
            actual_selling_price=to_decimal(sale["actual_selling_price"]),
            unit_purchase_cost=to_decimal(sale["unit_purchase_cost"]),
            unit_extra_cost=to_decimal(sale["unit_extra_cost"]),
        )
        if sm.is_loss_making:
            loss_sales.append((sale, sm))
            total_loss_amount += abs(sm.gross_profit)

    if loss_sales:
        total_loss_amount = round_money(total_loss_amount)
        loss_sales.sort(key=lambda pair: pair[1].gross_profit)
        evidence = []
        for sale, sm in loss_sales[:8]:
            evidence.append(
                {
                    "Record": f"Sale #{sale['id']} ({sale['sale_date']})",
                    "Product": f"{sale['product_name']} ({sale['product_sku']})",
                    "Qty": str(sale["quantity"]),
                    "Sold At": format_money(sale["actual_selling_price"], sym),
                    "Unit Cost": format_money(sm.unit_cost, sym),
                    "Profit": format_money(sm.gross_profit, sym),
                }
            )
        alerts.append(
            InsightAlert(
                category="loss_sale",
                severity="critical",
                title=f"{len(loss_sales)} recorded sale(s) resulted in a gross loss",
                summary=(
                    f"These discounted or zero-price sales lost a combined "
                    f"{format_money(total_loss_amount, sym)} below landed cost."
                ),
                formula=(
                    "Sale loss = (Actual Price * Qty) - ((Purchase Cost + Extra Cost) * Qty) "
                    f"; Total negative profit = -{format_money(total_loss_amount, sym)}"
                ),
                recommendation=(
                    "Use the Discount Simulator before offering price cuts to verify your "
                    "break-even discount ceiling."
                ),
                evidence=evidence,
            )
        )

    # 4. Low-margin products (< 15%)
    if low_margin_products:
        low_margin_products.sort(key=lambda pair: pair[1].margin_pct or ZERO)
        evidence = [
            {
                "Record": f"Product #{p['id']} ({p['sku']})",
                "Name": str(p["name"]),
                "Landed Cost": format_money(m.unit_cost, sym),
                "Selling Price": format_money(p["selling_price"], sym),
                "Unit Profit": format_money(m.unit_profit, sym),
                "Margin": f"{m.margin_pct:.2f}%",
            }
            for p, m in low_margin_products
        ]
        alerts.append(
            InsightAlert(
                category="low_margin",
                severity="warning",
                title=f"{len(low_margin_products)} product(s) operate below {LOW_MARGIN_LIMIT:.0f}% margin",
                summary=(
                    "Thin margins leave little buffer for supplier cost increases, freight, "
                    "returns, or promotional discounts."
                ),
                formula=(
                    "Margin % = ((Selling Price - Landed Cost) / Selling Price) * 100 "
                    f"< {LOW_MARGIN_LIMIT:.2f}%"
                ),
                recommendation=(
                    "Review supplier pricing and extra unit costs, or test modest price "
                    "adjustments on fast-moving low-margin items."
                ),
                evidence=evidence,
            )
        )

    # 5. Products with stock and zero sales history
    if dead_stock_report.no_sales_items:
        evidence = [
            {
                "Record": f"Product #{i.product_id} ({i.sku})",
                "Name": i.name,
                "Stock": f"{i.stock_quantity} units",
                "Unit Cost": format_money(i.unit_cost, sym),
                "Tied-Up Value": format_money(i.tied_up_value, sym),
                "Added": i.added_date.isoformat() if i.added_date else "Unknown",
            }
            for i in dead_stock_report.no_sales_items
        ]
        alerts.append(
            InsightAlert(
                category="no_sales_history",
                severity="warning",
                title=(
                    f"{len(dead_stock_report.no_sales_items)} stocked product(s) "
                    "have no sales history"
                ),
                summary=(
                    f"{format_money(dead_stock_report.no_sales_tied_up_value, sym)} of inventory "
                    "cost is tied up in products with zero recorded sales ever."
                ),
                formula="Tied-up value = SUM((Purchase Cost + Extra Cost) * Stock Qty) where total sales = 0",
                recommendation=(
                    "Verify whether these are brand-new arrivals or mis-listed items. "
                    "Consider bundles or test discounts while keeping price above landed cost."
                ),
                evidence=evidence,
            )
        )

    # 6. Stale stock (prior sales, none in configured window)
    if dead_stock_report.stale_items:
        evidence = [
            {
                "Record": f"Product #{i.product_id} ({i.sku})",
                "Name": i.name,
                "Stock": f"{i.stock_quantity} units",
                "Last Sale": i.last_sale_date.isoformat() if i.last_sale_date else "N/A",
                "Days Idle": f"{i.days_since_last_sale} days",
                "Tied-Up Value": format_money(i.tied_up_value, sym),
            }
            for i in dead_stock_report.stale_items
        ]
        alerts.append(
            InsightAlert(
                category="stale_stock",
                severity="warning",
                title=(
                    f"{len(dead_stock_report.stale_items)} product(s) have not sold in "
                    f"{dead_stock_report.threshold_days}+ days"
                ),
                summary=(
                    f"{format_money(dead_stock_report.stale_tied_up_value, sym)} of inventory "
                    f"cost last sold on or before {dead_stock_report.cutoff_date.isoformat()}."
                ),
                formula=(
                    f"Flagged when Stock > 0 and Last Sale Date <= "
                    f"{dead_stock_report.as_of.isoformat()} - {dead_stock_report.threshold_days} days "
                    f"({dead_stock_report.cutoff_date.isoformat()})"
                ),
                recommendation=(
                    "Pause reordering these SKUs and simulate clearance discounts to free "
                    "working capital."
                ),
                evidence=evidence,
            )
        )

    # 7. Out-of-stock products
    if out_of_stock_items:
        has_active_oos = any(int(p.get("sale_count", 0)) > 0 for p, _ in out_of_stock_items)
        evidence = [
            {
                "Record": f"Product #{p['id']} ({p['sku']})",
                "Name": str(p["name"]),
                "Remaining Stock": "0 units",
                "Last Sale": str(p.get("last_sale_date") or "Never sold"),
                "Unit Profit": format_money(m.unit_profit, sym),
            }
            for p, m in out_of_stock_items
        ]
        alerts.append(
            InsightAlert(
                category="out_of_stock",
                severity="critical" if has_active_oos else "warning",
                title=f"{len(out_of_stock_items)} product(s) are out of stock",
                summary=(
                    "Out-of-stock items have zero units available for sale. "
                    "Alerts stay active even when a product's low-stock threshold is set to 0."
                ),
                formula="Stock Qty == 0",
                recommendation=(
                    "Review sales history and decide whether to restock active profitable items "
                    "or keep discontinued SKUs retired."
                ),
                evidence=evidence,
            )
        )

    # 8. Active low-stock items (respecting per-product reorder thresholds)
    if low_stock_active:
        evidence = [
            {
                "Record": f"Product #{p['id']} ({p['sku']})",
                "Name": str(p["name"]),
                "Remaining Stock": f"{int(p['stock_quantity'])} units",
                "Alert Threshold": f"{eff} ({src})",
                "Last Sale": str(p.get("last_sale_date") or "N/A"),
                "Unit Profit": format_money(m.unit_profit, sym),
            }
            for p, m, eff, src in low_stock_active
        ]
        alerts.append(
            InsightAlert(
                category="low_stock",
                severity="info",
                title=f"{len(low_stock_active)} active product(s) are running low on stock",
                summary=(
                    f"These items have sales history, remain active within {dead_stock_report.threshold_days} "
                    "days, and are at or below their configured reorder alert threshold."
                ),
                formula=(
                    "0 < Stock Qty <= effective_threshold "
                    f"(custom reorder_level, else default {threshold_default}; 0 disables low-stock alert)"
                ),
                recommendation=(
                    "Review these active items before running out of stock. "
                    "Reorder threshold is an alert trigger only, not a restock quantity."
                ),
                evidence=evidence,
            )
        )

    # 8. High-margin proven sellers
    if high_margin_products:
        high_margin_products.sort(key=lambda pair: pair[1].margin_pct or ZERO, reverse=True)
        evidence = [
            {
                "Record": f"Product #{p['id']} ({p['sku']})",
                "Name": str(p["name"]),
                "Margin": f"{m.margin_pct:.2f}%",
                "Unit Profit": format_money(m.unit_profit, sym),
                "Units Sold": str(p.get("units_sold", 0)),
                "Max Safe Discount": f"{m.margin_pct:.2f}%",
            }
            for p, m in high_margin_products[:5]
        ]
        alerts.append(
            InsightAlert(
                category="high_margin_opportunity",
                severity="info",
                title=f"{len(high_margin_products)} proven product(s) earn >= {HIGH_MARGIN_LIMIT:.0f}% margin",
                summary=(
                    "High-margin items with recorded sales contribute disproportionately to "
                    "gross profit and offer more flexibility for bundles or loyalty offers."
                ),
                formula=f"Margin % >= {HIGH_MARGIN_LIMIT:.2f}% AND recorded sales count > 0",
                recommendation=(
                    "Feature these products prominently or pair them with slower-moving stock "
                    "in bundle promotions."
                ),
                evidence=evidence,
            )
        )

    alerts.sort(key=lambda a: (SEVERITY_ORDER.get(a.severity, 9), a.title.lower()))
    return alerts
