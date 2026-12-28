# BizLens

**BizLens** is a lightweight, open-source, offline-first business web app built for small retailers and distributors to understand **product profitability**, **discount impact**, and **slow-moving (dead) inventory**.

It runs entirely on CPU with **zero paid APIs, zero cloud services, zero telemetry, zero local LLM, zero Docker, and zero frontend frameworks**.

---

## MVP Features

1. **Product Management (`/products`)** — Add, edit, delete, and search products with SKU, name, purchase cost, selling price, extra cost per unit (shipping, packaging, duties), and stock quantity.
2. **Sales Records (`/sales`)** — Record product, quantity, actual selling price, and sale date. Automatically snapshots the product's cost at the time of sale (so future price/cost edits never distort history) and atomically subtracts stock to prevent overselling. Allows undoing a sale to restore stock.
3. **Dashboard (`/`)** — Displays Revenue, Gross Profit, Profit Margin, and Inventory Value (cost basis + retail context) plus recent sales and top insights.
4. **Discount Simulator (`/simulator`)** — Compares unit and total profit **before vs. after** a percentage or fixed-amount discount. Flags **loss-making** and **break-even** prices, calculates your maximum safe discount, and estimates units needed to match original profit.
5. **Dead Stock Analysis (`/dead-stock`)** — Flags products with remaining stock and no sales within a configurable inactivity period (default: `90` days). Clearly distinguishes **No Sales History** (never sold) from **Stale Stock** (sold previously, idle beyond threshold).
6. **Business Insights (`/insights`)** — Explains every alert (`loss_maker`, `loss_sale`, `zero_price_product`, `low_margin`, `no_sales_history`, `stale_stock`, `low_stock`, `high_margin_opportunity`) with the exact calculation formula and underlying product/sale records.

---

## Tech Stack

- **Python 3.11+** (tested on Python 3.14.10)
- **Flask 3.1** (the only runtime dependency)
- **SQLite 3** (stdlib, parameterized SQL queries, WAL mode, foreign keys enabled)
- **Decimal** (exact half-up monetary math — no floating-point drift)
- **HTML, CSS, and vanilla JavaScript** (zero CDN requests or inline scripts/styles)
- **pytest** (automated unit, database, insight, security, and route tests)

Hardware footprint: runs effortlessly on **4 GB RAM** laptops with CPU only.

---

## Windows Setup Instructions (PowerShell)

```powershell
# 1. Clone the repository and open the project folder
git clone https://github.com/apdjn175-oss/bizlens.git
cd bizlens

# 2. Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\Activate.ps1

# 3. Install runtime + test dependencies
pip install -r requirements-dev.txt
```

*(If PowerShell blocks `Activate.ps1`, run `.venv\Scripts\python.exe` directly for the commands below — no execution policy change required.)*

### Load Fictional Demo Data (Optional)

BizLens includes a fictional coffee & kitchenware distributor dataset (10 products, 13 sales) that showcases profitable items, thin margins, a loss-making price, a zero-price sample, stale stock, and items with no sales history.

```powershell
# Safe load: refuses to overwrite or duplicate if the database already has records
python scripts/load_demo_data.py

# Or via Flask CLI
flask --app app load-demo-data

# To replace existing records intentionally (asks you to type YES)
python scripts/load_demo_data.py --reset
```

### Run the App Offline

```powershell
python app.py
```

Open your browser to **http://127.0.0.1:5000**.

Optional environment variables:
- `BIZLENS_HOST` — defaults to `127.0.0.1`
- `BIZLENS_PORT` — defaults to `5000`
- `BIZLENS_DEBUG` — defaults to `0` (disabled)
- `BIZLENS_CURRENCY_SYMBOL` — defaults to `$` (e.g., `₹`, `£`, `€`)
- `BIZLENS_DATABASE_PATH` — defaults to `instance/bizlens.db`
- `BIZLENS_SECRET_KEY` — optional; if unset, a fresh random key is generated at startup via `secrets.token_hex(32)`

---

## Running Tests

```powershell
# Activate venv first, or call .venv\Scripts\python.exe directly
pytest
```

All tests use isolated temporary SQLite databases and verify:
- Exact `Decimal` profit, margin, landed cost, and inventory value math
- Discount simulation (profitable, break-even, loss-making, 100% discount, out-of-range rejection)
- Zero selling prices (returns `N/A` margin, never crashes with `ZeroDivisionError`)
- Server-side input validation (negative values, >2 decimals, non-integers, invalid/future dates, duplicate SKUs)
- SQLite parameterized CRUD, cost snapshots, oversell protection, stock restore on sale undo, and safe demo loader
- Explainable insights formulas and evidence records
- Full Flask route flows, CSRF rejection (`400`), XSS escaping, strict CSP headers, and zero external URLs

---

## Core Calculation Formulas

All currency calculations use `Decimal` rounded to 2 decimal places (`ROUND_HALF_UP`). Money values are stored as exact decimal `TEXT` in SQLite (never IEEE 754 `REAL`).

| Metric | Formula | Zero-Price / Edge Handling |
|---|---|---|
| **Landed Unit Cost** | `purchase_cost + extra_cost_per_unit` | `0.00` allowed |
| **Unit Gross Profit** | `selling_price - landed_unit_cost` | Negative values flagged as loss-making |
| **Profit Margin (%)** | `(gross_profit / revenue) × 100` | Returns `None` (`N/A`) when revenue or price is `0` |
| **Sale Revenue** | `actual_selling_price × quantity` | Zero-price giveaways yield `0.00` revenue |
| **Sale COGS** | `(unit_purchase_cost + unit_extra_cost) × quantity` | Uses cost snapshot recorded at sale time |
| **Sale Gross Profit** | `sale_revenue - sale_cogs` | Giveaways report negative profit equal to COGS |
| **Inventory Value (Cost)** | `Σ (landed_unit_cost × stock_quantity)` | Retail value shown separately for context |
| **Discounted Price (%)** | `selling_price - round(selling_price × pct / 100)` | Rejects `< 0%` or `> 100%` |
| **Discounted Price (Fixed)** | `selling_price - amount` | Rejects `< 0` or `> selling_price` |
| **Max Safe Discount** | `max(0, selling_price - landed_unit_cost)` | Zero if already at or below cost |
| **Break-Even Volume** | `ceil(total_profit_before / unit_profit_after)` | Only shown when both unit profits > 0 |
| **Stale Stock** | `stock_quantity > 0` and `last_sale_date ≤ today - N days` | Distinct from `No Sales History` (0 sales ever) |

---

## Security & Privacy

Built as a **local, single-user prototype**:
- Binds to `127.0.0.1` with debug mode **disabled** by default
- Server-side validation rejects invalid prices, quantities, SKUs, and dates
- Parameterized SQL queries (`?` placeholders) prevent SQL injection
- Jinja2 auto-escaping protects against XSS (no `innerHTML` with user data)
- Synchronizer-token CSRF protection (`hmac.compare_digest`) enforces tokens on all state-changing HTTP requests (`POST`, `PUT`, `PATCH`, `DELETE`)
- Strict response headers: `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`
- Session cookies set to `HttpOnly` and `SameSite=Lax`
- No hardcoded secrets; `.env`, `instance/`, `*.db`, `*.log`, and `exports/` are gitignored
- Zero external requests, analytics, or telemetry

### What Must Change Before Public or Multi-User Deployment

Do **not** expose this MVP directly to the internet or share it across multiple untrusted users. Before production/multi-user use, add:
1. **Authentication** — Secure user login (Argon2id/bcrypt password hashing, session rotation, MFA option, lockout/throttling).
2. **Authorization & Tenant Isolation** — Role-based access control (owner/staff/read-only) and per-organization `tenant_id` scoping on every query.
3. **HTTPS / TLS & Secure Cookies** — Serve exclusively over HTTPS behind a reverse proxy (Caddy/Nginx), enable HSTS, and set `SESSION_COOKIE_SECURE = True`.
4. **Production WSGI Server** — Replace Flask's built-in development server with a production server (e.g., Waitress on Windows, Gunicorn on Linux).
5. **Persistent Secret Management** — Supply a strong, stable `BIZLENS_SECRET_KEY` via a secret manager or protected server environment (not committed to Git).
6. **Database Hardening & Backups** — Migrate to PostgreSQL if concurrent multi-user writes grow; schedule encrypted automated backups and restore tests.
7. **Audit Logging & Rate Limiting** — Log auth events and destructive edits without storing secrets, and apply rate limits to write/login endpoints.

---

## Limitations

- Single-currency display (`BIZLENS_CURRENCY_SYMBOL`); no multi-currency conversion.
- Single-user local SQLite database; no built-in login or multi-warehouse tracking.
- Uses **current landed cost snapshot** at sale time (weighted-average or FIFO lot accounting is not yet implemented).
- No tax/VAT/GST invoice calculation, supplier purchase orders, or barcode scanner integration.
- Dead stock calculation uses the `created_at` date for "Days Listed" on products with no sales history.
- Changing `BIZLENS_SECRET_KEY` (or restarting without one set) invalidates active browser sessions/CSRF tokens — simply refresh the page.

---

## Project Structure

```text
bizlens/
├── app.py                   # Entry point (127.0.0.1, debug=False)
├── requirements.txt         # Runtime dependency (Flask only)
├── requirements-dev.txt     # Runtime + pytest
├── pyproject.toml           # pytest configuration
├── LICENSE                  # MIT License
├── scripts/
│   └── load_demo_data.py    # Safe standalone fictional demo loader
├── bizlens/
│   ├── __init__.py          # App factory, CSRF, CSP headers, CLI
│   ├── config.py            # Local configuration & thresholds
│   ├── db.py                # Parameterized SQLite queries & transactions
│   ├── calculations.py      # Pure Decimal business math
│   ├── validators.py        # Strict server-side input validation
│   ├── insights.py          # Explainable alerts with formulas & evidence
│   ├── demo_data.py         # Fictional coffee/kitchenware dataset
│   ├── routes/              # Flask blueprints (one per MVP feature)
│   ├── static/              # Offline CSS & minimal vanilla JS
│   └── templates/           # Accessible Jinja2 templates
└── tests/                   # Unit, DB, insight, security & route tests
```

---

## Proposed Next Milestone: CSV Import / Export

Once you have reviewed the MVP, the recommended next milestone is **CSV Import / Export**:
- **Export** products, sales history, dead stock reports, and insight summaries to CSV (using UTF-8 with formula-injection neutralization for Excel safety, e.g., prefixing cells starting with `=`, `+`, `-`, `@`).
- **Import** products and historical sales from CSV with:
  - strict server-side validation reusing `bizlens/validators.py`
  - a dry-run preview showing rows to add/skip/error before writing
  - atomic SQLite transaction commit and clear row-level error reporting
  - file size limits, extension/MIME checks, and CSRF protection.

---

## License

Released under the [MIT License](LICENSE).
