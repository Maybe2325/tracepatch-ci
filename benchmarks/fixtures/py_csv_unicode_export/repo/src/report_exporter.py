from __future__ import annotations

import csv
import io
from typing import Any

CSV_COLUMNS = ["invoice_id", "customer", "currency", "amount", "tax", "total"]


def format_currency_amount(value: float | int | str | None) -> str:
    """Format a monetary value to 2 decimal places."""
    # Buggy: None crashes round() and IEEE-754 float causes 2.675 -> 2.67 drift
    rounded = round(value, 2)  # type: ignore[arg-type]
    return f"{rounded:.2f}"


def export_invoices_csv(rows: list[dict[str, Any]]) -> str:
    """Export invoice rows to a UTF-8 CSV string."""
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS)
    writer.writeheader()

    for row in rows:
        raw_amount = row.get("amount")
        raw_tax = row.get("tax")
        amount_str = format_currency_amount(raw_amount)
        tax_str = format_currency_amount(raw_tax)
        # Buggy: float addition compounds drift and crashes if either is None
        total_str = format_currency_amount(float(raw_amount) + float(raw_tax))  # type: ignore[arg-type]

        writer.writerow(
            {
                "invoice_id": str(row.get("invoice_id", "")),
                "customer": str(row.get("customer", "")),
                "currency": str(row.get("currency", "USD")),
                "amount": amount_str,
                "tax": tax_str,
                "total": total_str,
            }
        )

    return buffer.getvalue()
