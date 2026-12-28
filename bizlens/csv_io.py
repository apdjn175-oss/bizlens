"""Safe product CSV import and export utilities for BizLens.

Reuses ``validate_product_form`` for row validation, enforces upload byte/row
limits, keeps monetary values as ``Decimal`` strings, and neutralizes spreadsheet
formula-injection characters on export. Zero Flask or SQLite dependencies.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from bizlens.config import MAX_CSV_ROWS, MAX_CSV_UPLOAD_BYTES
from bizlens.validators import validate_product_form

REQUIRED_COLUMNS = (
    "sku",
    "name",
    "purchase_cost",
    "selling_price",
    "stock_quantity",
)
PRODUCT_CSV_COLUMNS = (
    "sku",
    "name",
    "purchase_cost",
    "selling_price",
    "extra_cost_per_unit",
    "stock_quantity",
    "reorder_level",
)

# Characters that spreadsheet apps (Excel, LibreOffice, Sheets) can interpret as formulas.
FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula injection when exporting CSV cells."""
    text = "" if value is None else str(value)
    if not text:
        return ""
    if text[0] in FORMULA_TRIGGER_CHARS or text.lstrip()[:1] in ("=", "+", "-", "@"):
        return f"'{text}"
    return text


def sample_products_csv() -> str:
    """Return a downloadable sample CSV with fictional products distinct from demo data."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(PRODUCT_CSV_COLUMNS)
    writer.writerows(
        [
            ("IMP-MUG-12", "Stoneware Coffee Mug 350ml", "3.80", "11.50", "0.70", "25", "10"),
            ("IMP-TEA-GRN", "Organic Sencha Tin 100g", "5.40", "14.00", "0.60", "18", ""),
            ("IMP-SPOON-ST", "Stainless Measuring Scoop", "1.25", "4.50", "0.25", "40", "0"),
        ]
    )
    return buffer.getvalue()


def export_products_csv(products: Sequence[Mapping[str, Any]]) -> str:
    """Serialize product rows to a spreadsheet-safe UTF-8 CSV string."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(PRODUCT_CSV_COLUMNS)
    for prod in products:
        row_values: list[str] = []
        for col in PRODUCT_CSV_COLUMNS:
            val = prod.get(col, "")
            row_values.append("" if val is None else sanitize_csv_cell(val))
        writer.writerow(row_values)
    return buffer.getvalue()


@dataclass(frozen=True)
class CsvPreviewRow:
    """Validation result for a single CSV data row."""

    row_number: int
    raw: dict[str, str]
    status: str  # "valid", "duplicate", or "invalid"
    cleaned: dict[str, str] | None
    errors: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CsvPreviewResult:
    """Complete CSV parse and validation preview before committing any writes."""

    rows: list[CsvPreviewRow]
    file_errors: list[str]
    ignored_columns: list[str]
    valid_count: int
    duplicate_count: int
    invalid_count: int

    @property
    def total_count(self) -> int:
        return len(self.rows)

    @property
    def can_import(self) -> bool:
        return (
            not self.file_errors
            and self.total_count > 0
            and self.invalid_count == 0
            and self.duplicate_count == 0
        )

    @property
    def valid_payload(self) -> list[dict[str, Any]]:
        """Return JSON-safe cleaned rows for server-side staging."""
        return [row.cleaned for row in self.rows if row.status == "valid" and row.cleaned is not None]


def _empty_error_result(errors: list[str], ignored_columns: list[str] | None = None) -> CsvPreviewResult:
    return CsvPreviewResult(
        rows=[],
        file_errors=errors,
        ignored_columns=ignored_columns or [],
        valid_count=0,
        duplicate_count=0,
        invalid_count=0,
    )


def parse_and_validate_products_csv(
    raw_bytes: bytes,
    existing_skus: set[str],
    *,
    max_bytes: int = MAX_CSV_UPLOAD_BYTES,
    max_rows: int = MAX_CSV_ROWS,
) -> CsvPreviewResult:
    """Parse uploaded CSV bytes and validate every row without mutating the database."""
    if not raw_bytes:
        return _empty_error_result(["The uploaded CSV file is empty."])

    if len(raw_bytes) > max_bytes:
        limit_kb = max_bytes // 1024
        return _empty_error_result(
            [f"File exceeds the maximum allowed size of {limit_kb} KB."]
        )

    if b"\x00" in raw_bytes:
        return _empty_error_result(
            ["The uploaded file appears to be binary, not a plain-text UTF-8 CSV."]
        )

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _empty_error_result(
            ["Could not read the file as UTF-8 text. Save the CSV as UTF-8 and try again."]
        )

    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        raw_header = next(reader)
    except StopIteration:
        return _empty_error_result(["The uploaded CSV file contains no header row."])

    headers = [col.strip().lower() for col in raw_header]
    if any(not h for h in headers):
        return _empty_error_result(["Header row contains an empty column name."])

    if len(headers) != len(set(headers)):
        return _empty_error_result(["Header row contains duplicate column names."])

    missing = [col for col in REQUIRED_COLUMNS if col not in headers]
    if missing:
        return _empty_error_result(
            [f"Missing required column(s): {', '.join(missing)}."]
        )

    ignored_columns = [col for col in headers if col not in PRODUCT_CSV_COLUMNS]
    existing_upper = {s.strip().upper() for s in existing_skus}
    seen_in_file: dict[str, int] = {}

    preview_rows: list[CsvPreviewRow] = []
    valid_count = 0
    duplicate_count = 0
    invalid_count = 0

    for row_number, raw_row in enumerate(reader, start=2):
        if all(not cell.strip() for cell in raw_row):
            continue

        if len(preview_rows) >= max_rows:
            return _empty_error_result(
                [f"CSV exceeds the maximum limit of {max_rows:,} data rows per import."],
                ignored_columns=ignored_columns,
            )

        if len(raw_row) > len(headers):
            raw_map = {col: "" for col in PRODUCT_CSV_COLUMNS}
            raw_map["sku"] = raw_row[0].strip() if raw_row else ""
            preview_rows.append(
                CsvPreviewRow(
                    row_number=row_number,
                    raw=raw_map,
                    status="invalid",
                    cleaned=None,
                    errors={
                        "row": (
                            f"Expected {len(headers)} column(s), found {len(raw_row)}. "
                            "Check for unquoted commas."
                        )
                    },
                )
            )
            invalid_count += 1
            continue

        # Pad short rows with empty strings so field validators report exact missing fields
        padded = raw_row + [""] * (len(headers) - len(raw_row))
        mapped = {headers[i]: padded[i].strip() for i in range(len(headers))}
        display_raw = {col: mapped.get(col, "") for col in PRODUCT_CSV_COLUMNS}

        validation = validate_product_form(display_raw)
        if not validation.is_valid:
            preview_rows.append(
                CsvPreviewRow(
                    row_number=row_number,
                    raw=display_raw,
                    status="invalid",
                    cleaned=None,
                    errors=dict(validation.errors),
                )
            )
            invalid_count += 1
            continue

        sku = str(validation.data["sku"])
        if sku in existing_upper:
            preview_rows.append(
                CsvPreviewRow(
                    row_number=row_number,
                    raw=display_raw,
                    status="duplicate",
                    cleaned=None,
                    errors={"sku": f"SKU '{sku}' already exists in your catalog."},
                )
            )
            duplicate_count += 1
            continue

        if sku in seen_in_file:
            first_row = seen_in_file[sku]
            preview_rows.append(
                CsvPreviewRow(
                    row_number=row_number,
                    raw=display_raw,
                    status="duplicate",
                    cleaned=None,
                    errors={"sku": f"Duplicate SKU '{sku}' in this CSV (also on row {first_row})."},
                )
            )
            duplicate_count += 1
            continue

        seen_in_file[sku] = row_number
        cleaned = {
            "sku": sku,
            "name": str(validation.data["name"]),
            "purchase_cost": f"{validation.data['purchase_cost']:.2f}",
            "selling_price": f"{validation.data['selling_price']:.2f}",
            "extra_cost_per_unit": f"{validation.data['extra_cost_per_unit']:.2f}",
            "stock_quantity": str(validation.data["stock_quantity"]),
            "reorder_level": (
                ""
                if validation.data["reorder_level"] is None
                else str(validation.data["reorder_level"])
            ),
        }
        preview_rows.append(
            CsvPreviewRow(
                row_number=row_number,
                raw=display_raw,
                status="valid",
                cleaned=cleaned,
            )
        )
        valid_count += 1

    if not preview_rows:
        return _empty_error_result(
            ["The CSV has a header row but no product data rows."],
            ignored_columns=ignored_columns,
        )

    return CsvPreviewResult(
        rows=preview_rows,
        file_errors=[],
        ignored_columns=ignored_columns,
        valid_count=valid_count,
        duplicate_count=duplicate_count,
        invalid_count=invalid_count,
    )
