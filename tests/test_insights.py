"""Tests for explainable business insights engine."""

from __future__ import annotations

from datetime import date

from bizlens.calculations import analyze_dead_stock
from bizlens.db import list_products_with_last_sale, list_sales
from bizlens.demo_data import load_demo_data
from bizlens.insights import build_insights


def test_insights_on_empty_data() -> None:
    report = analyze_dead_stock([], threshold_days=90, as_of=date(2026, 12, 28))
    alerts = build_insights([], [], report, as_of=date(2026, 12, 28))
    assert alerts == []


def test_insights_cover_demo_dataset_with_formulas_and_evidence(db_conn) -> None:
    today = date(2026, 12, 28)
    load_demo_data(db_conn, today=today)

    products = list_products_with_last_sale(db_conn)
    sales = list_sales(db_conn)
    dead_report = analyze_dead_stock(products, threshold_days=90, as_of=today)
    alerts = build_insights(products, sales, dead_report, as_of=today)

    categories = {a.category for a in alerts}
    assert "loss_maker" in categories
    assert "loss_sale" in categories
    assert "zero_price_product" in categories
    assert "low_margin" in categories
    assert "no_sales_history" in categories
    assert "stale_stock" in categories
    assert "low_stock" in categories
    assert "high_margin_opportunity" in categories

    for alert in alerts:
        assert alert.formula.strip() != ""
        assert alert.summary.strip() != ""
        assert alert.recommendation.strip() != ""
        assert len(alert.evidence) >= 1

    # Critical alerts appear first
    severities = [a.severity for a in alerts]
    assert severities[0] == "critical"
    assert severities[-1] == "info"
