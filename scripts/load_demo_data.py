"""Safe standalone CLI script to load fictional demo data into BizLens.

Usage:
    python scripts/load_demo_data.py          # Fails safely if DB is non-empty
    python scripts/load_demo_data.py --reset  # Prompts before replacing records
    python scripts/load_demo_data.py --reset --yes  # Non-interactive replace
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bizlens.config import Config
from bizlens.db import get_connection, init_db
from bizlens.demo_data import DemoDataRefusedError, load_demo_data


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Load fictional demo products and sales into BizLens."
    )
    parser.add_argument(
        "--db",
        default=Config.DATABASE_PATH,
        help="Path to the SQLite database file (default: instance/bizlens.db).",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete existing products and sales before loading demo data.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip interactive confirmation prompt when used with --reset.",
    )
    args = parser.parse_args()

    if args.reset and not args.yes:
        reply = input(
            f"This will DELETE all existing records in '{args.db}'. Type YES to continue: "
        ).strip()
        if reply != "YES":
            print("Cancelled. No data was modified.")
            return 1

    init_db(args.db)
    conn = get_connection(args.db)
    try:
        products_count, sales_count = load_demo_data(conn, reset=args.reset)
    except DemoDataRefusedError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()

    print(
        f"Loaded {products_count} fictional demo products and {sales_count} demo sales "
        f"into '{args.db}'."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
