from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from report_exporter import CSV_COLUMNS, export_invoices_csv, format_currency_amount


def test_format_currency_handles_none_and_half_up() -> None:
    assert format_currency_amount(None) == "0.00"
    assert format_currency_amount(2.675) == "2.68"
    assert format_currency_amount("1.005") == "1.01"


def test_export_csv_handles_none_tax_and_unicode_customer() -> None:
    csv_text = export_invoices_csv(
        [
            {
                "invoice_id": "INV-101",
                "customer": "München Café 张三",
                "currency": "EUR",
                "amount": "2.675",
                "tax": None,
            },
            {
                "invoice_id": "INV-102",
                "customer": "Acme Corp",
                "currency": "USD",
                "amount": 0.1,
                "tax": 0.2,
            },
        ]
    )
    reader = csv.DictReader(io.StringIO(csv_text))
    assert reader.fieldnames == CSV_COLUMNS
    rows = list(reader)
    assert len(rows) == 2
    assert rows[0]["customer"] == "München Café 张三"
    assert rows[0]["amount"] == "2.68"
    assert rows[0]["tax"] == "0.00"
    assert rows[0]["total"] == "2.68"
    assert rows[1]["total"] == "0.30"
