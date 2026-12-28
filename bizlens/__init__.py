"""BizLens Flask application factory and security middleware."""

from __future__ import annotations

import hmac
import secrets
import sqlite3
from decimal import Decimal
from typing import Any

import click
from flask import Flask, abort, current_app, g, render_template, request, session
from werkzeug.exceptions import HTTPException

from bizlens.calculations import format_money
from bizlens.config import Config, DEFAULT_CURRENCY_CODE, SUPPORTED_CURRENCIES
from bizlens.db import get_connection, get_currency_code, init_db
from bizlens.demo_data import DemoDataRefusedError, load_demo_data


def get_db() -> sqlite3.Connection:
    """Return the per-request SQLite connection."""
    if "db" not in g:
        g.db = get_connection(current_app.config["DATABASE_PATH"])
    return g.db


def get_active_currency(conn: sqlite3.Connection | None = None) -> tuple[str, str]:
    """Return (currency_code, display_symbol) for the current app/request.

    Prefers the persisted ``settings.currency_code`` value; if unset, falls back
    to ``BIZLENS_CURRENCY_SYMBOL`` (matching a supported code when possible) or USD ($).
    """
    active_conn = conn or get_db()
    saved_code = get_currency_code(active_conn)
    if saved_code is not None:
        return saved_code, SUPPORTED_CURRENCIES[saved_code]["symbol"]

    configured_symbol = str(current_app.config.get("CURRENCY_SYMBOL", "$"))
    for code, info in SUPPORTED_CURRENCIES.items():
        if info["symbol"] == configured_symbol or info["symbol"].strip() == configured_symbol.strip():
            return code, configured_symbol
    return DEFAULT_CURRENCY_CODE, configured_symbol


def get_csrf_token() -> str:
    """Return the session's CSRF token, creating one if absent."""
    token = session.get("_csrf_token")
    if not token or not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def create_app(config_object: type[Config] | None = None, **overrides: Any) -> Flask:
    """Create and configure the BizLens Flask application."""
    app = Flask(__name__)
    app.config.from_object(config_object or Config)
    app.config.update(overrides)
    app.config.setdefault("CSRF_ENABLED", True)

    init_db(app.config["DATABASE_PATH"])

    @app.teardown_appcontext
    def close_db(exception: BaseException | None) -> None:
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    @app.before_request
    def enforce_csrf() -> None:
        if not app.config.get("CSRF_ENABLED", True):
            return
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            expected = session.get("_csrf_token", "")
            supplied = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
            if not expected or not supplied or not hmac.compare_digest(str(expected), str(supplied)):
                abort(
                    400,
                    description="Invalid or missing CSRF token. Please refresh the page and try again.",
                )

    @app.after_request
    def apply_security_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self'; "
            "img-src 'self' data:; "
            "form-action 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        return response

    @app.context_processor
    def inject_template_helpers() -> dict[str, Any]:
        active_code, active_symbol = get_active_currency()
        return {
            "csrf_token": get_csrf_token,
            "currency_symbol": active_symbol.strip(),
            "active_currency_code": active_code,
            "supported_currencies": SUPPORTED_CURRENCIES,
        }

    @app.template_filter("money")
    def money_filter(value: Decimal | str | int | None) -> str:
        if value is None:
            return "N/A"
        _, active_symbol = get_active_currency()
        return format_money(value, symbol=active_symbol)

    @app.template_filter("pct")
    def pct_filter(value: Decimal | str | int | None) -> str:
        if value is None:
            return "N/A"
        return f"{Decimal(str(value)):.2f}%"

    # Register route blueprints
    from bizlens.routes.dashboard import bp as dashboard_bp
    from bizlens.routes.dead_stock import bp as dead_stock_bp
    from bizlens.routes.insights import bp as insights_bp
    from bizlens.routes.movements import bp as movements_bp
    from bizlens.routes.products import bp as products_bp
    from bizlens.routes.profit_analytics import bp as profit_analytics_bp
    from bizlens.routes.purchases import bp as purchases_bp
    from bizlens.routes.sales import bp as sales_bp
    from bizlens.routes.simulator import bp as simulator_bp
    from bizlens.routes.stock_alerts import bp as stock_alerts_bp
    from bizlens.routes.suppliers import bp as suppliers_bp
    from bizlens.routes.valuation import bp as valuation_bp

    app.register_blueprint(dashboard_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(suppliers_bp)
    app.register_blueprint(purchases_bp)
    app.register_blueprint(sales_bp)
    app.register_blueprint(profit_analytics_bp)
    app.register_blueprint(simulator_bp)
    app.register_blueprint(dead_stock_bp)
    app.register_blueprint(stock_alerts_bp)
    app.register_blueprint(valuation_bp)
    app.register_blueprint(movements_bp)
    app.register_blueprint(insights_bp)

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    @app.errorhandler(500)
    def handle_error(err: Exception):
        if isinstance(err, HTTPException):
            code = err.code or 500
            title = err.name
            message = err.description
        else:
            code = 500
            title = "Internal Server Error"
            message = "An unexpected error occurred. Check the local terminal for details."
        return render_template("error.html", code=code, title=title, message=message), code

    @app.cli.command("load-demo-data")
    @click.option(
        "--reset",
        is_flag=True,
        help="Delete existing products and sales before loading fictional demo data.",
    )
    def cli_load_demo_data(reset: bool) -> None:
        """Load fictional demo products and sales safely."""
        if reset:
            click.confirm(
                f"This will DELETE all records in '{app.config['DATABASE_PATH']}'. Continue?",
                abort=True,
            )
        conn = get_connection(app.config["DATABASE_PATH"])
        try:
            p_count, s_count = load_demo_data(conn, reset=reset)
        except DemoDataRefusedError as exc:
            raise click.ClickException(str(exc)) from exc
        finally:
            conn.close()
        click.echo(f"Loaded {p_count} fictional demo products and {s_count} demo sales.")

    return app
