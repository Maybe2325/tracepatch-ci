from __future__ import annotations

import json
import os
import re
from typing import Any, Literal

from dotenv import load_dotenv
from openai import OpenAI

from tracepatch.tracing import (
    count_messages_tokens,
    count_tokens_approx,
    model_chat_span,
    scrub_sensitive_text,
)

load_dotenv(override=False)

# Open-weight reference pricing (USD per 1M tokens, e.g. DeepSeek-V3 / Qwen2.5-Coder)
INPUT_USD_PER_M = 0.27
OUTPUT_USD_PER_M = 1.10

_RE_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def resolve_effective_mode(
    requested_mode: str = "auto",
) -> Literal["deterministic", "live"]:
    """Resolve execution mode between deterministic benchmark replay and live OpenAI-compatible LLM."""
    mode = (requested_mode or "auto").strip().lower()
    if mode == "auto":
        env_mode = os.environ.get("TRACEPATCH_MODE", "auto").strip().lower()
        if env_mode in ("deterministic", "live"):
            mode = env_mode

    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if mode == "live":
        if not api_key:
            raise ValueError(
                "Live LLM mode requested, but OPENAI_API_KEY is not configured in environment."
            )
        return "live"
    if mode == "deterministic":
        return "deterministic"
    return "live" if api_key else "deterministic"


def get_configured_model_name() -> str:
    return os.environ.get("OPENAI_MODEL", "").strip() or "deepseek-chat"


def estimate_cost_usd(input_tokens: int, output_tokens: int) -> float:
    cost = (
        input_tokens * INPUT_USD_PER_M + output_tokens * OUTPUT_USD_PER_M
    ) / 1_000_000.0
    return round(cost, 6)


_DETERMINISTIC_SOLUTIONS: dict[str, dict[int, dict[str, str]]] = {
    "py_pagination_offbyone": {
        1: {
            "root_cause": (
                "paginate_items() computed `end = start + page_size - 1`, omitting the final "
                "element of every page slice, and computed `total_pages` without a floor of 1 "
                "for empty item sequences."
            ),
            "updated_source": '''from __future__ import annotations

from typing import Any, TypeVar

T = TypeVar("T")


def paginate_items(
    items: list[T],
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    """Slice a sequence into a paginated response payload."""
    if page_size <= 0:
        raise ValueError("page_size must be a positive integer")
    if page < 1:
        raise ValueError("page must be >= 1")

    total_items = len(items)
    total_pages = max(1, (total_items + page_size - 1) // page_size)

    start = (page - 1) * page_size
    end = start + page_size
    page_items = items[start:end]

    return {
        "items": page_items,
        "page": page,
        "page_size": page_size,
        "total_items": total_items,
        "total_pages": total_pages,
        "has_next": page < total_pages,
        "has_prev": page > 1,
    }
''',
        },
        2: {
            "root_cause": (
                "Added optional `clamp_page: bool = False` parameter to safely clamp out-of-range "
                "page requests when requested while keeping default signature behavior and return "
                "metadata identical."
            ),
            "updated_source": '''from __future__ import annotations

from typing import Any, TypeVar

T = TypeVar("T")


def paginate_items(
    items: list[T],
    page: int = 1,
    page_size: int = 10,
    clamp_page: bool = False,
) -> dict[str, Any]:
    """Slice a sequence into a paginated response payload."""
    if page_size <= 0:
        raise ValueError("page_size must be a positive integer")
    if page < 1:
        raise ValueError("page must be >= 1")

    total_items = len(items)
    total_pages = max(1, (total_items + page_size - 1) // page_size)
    effective_page = min(page, total_pages) if clamp_page else page

    start = (effective_page - 1) * page_size
    end = start + page_size
    page_items = items[start:end]

    return {
        "items": page_items,
        "page": effective_page,
        "page_size": page_size,
        "total_items": total_items,
        "total_pages": total_pages,
        "has_next": effective_page < total_pages,
        "has_prev": effective_page > 1,
    }
''',
        },
    },
    "py_config_schema_drift": {
        1: {
            "root_cause": (
                "parse_service_config() called Python `bool('false')` (always True for non-empty "
                "strings) and left `APP_PORT` uncoerced as a string without integer range "
                "validation (1..65535)."
            ),
            "updated_source": '''from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

_TRUTHY_VALUES = {"1", "true", "yes", "on"}
_FALSY_VALUES = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class ServiceConfig:
    app_env: str
    debug: bool
    port: int
    allowed_hosts: list[str]


def _parse_bool(raw_value: str) -> bool:
    normalized = str(raw_value).strip().lower()
    if normalized in _TRUTHY_VALUES:
        return True
    if normalized in _FALSY_VALUES:
        return False
    raise ValueError(f"Invalid boolean config value: {raw_value!r}")


def _parse_port(raw_value: str) -> int:
    text = str(raw_value).strip()
    if not text or not text.isdigit():
        raise ValueError(f"Invalid port value: {raw_value!r}")
    port = int(text)
    if port < 1 or port > 65535:
        raise ValueError(f"Port out of valid range 1..65535: {port}")
    return port


def parse_service_config(env: Mapping[str, str]) -> ServiceConfig:
    """Parse service configuration from environment mapping."""
    app_env = env.get("APP_ENV", "production")
    debug = _parse_bool(env.get("APP_DEBUG", "false"))
    port = _parse_port(env.get("APP_PORT", "8080"))

    raw_hosts = env.get("ALLOWED_HOSTS", "localhost")
    allowed_hosts = [item for item in raw_hosts.split(",") if item]

    return ServiceConfig(
        app_env=app_env,
        debug=debug,
        port=port,
        allowed_hosts=allowed_hosts,
    )
''',
        },
        2: {
            "root_cause": (
                "Added whitespace/case normalization on APP_ENV, APP_DEBUG, and ALLOWED_HOSTS "
                "entries while strictly preserving ValueError checks for invalid APP_PORT values."
            ),
            "updated_source": '''from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

_TRUTHY_VALUES = {"1", "true", "yes", "on"}
_FALSY_VALUES = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class ServiceConfig:
    app_env: str
    debug: bool
    port: int
    allowed_hosts: list[str]


def _parse_bool(raw_value: str) -> bool:
    normalized = str(raw_value).strip().lower()
    if normalized in _TRUTHY_VALUES:
        return True
    if normalized in _FALSY_VALUES:
        return False
    raise ValueError(f"Invalid boolean config value: {raw_value!r}")


def _parse_port(raw_value: str) -> int:
    text = str(raw_value).strip()
    if not text or not text.isdigit():
        raise ValueError(f"Invalid port value: {raw_value!r}")
    port = int(text)
    if port < 1 or port > 65535:
        raise ValueError(f"Port out of valid range 1..65535: {port}")
    return port


def parse_service_config(env: Mapping[str, str]) -> ServiceConfig:
    """Parse service configuration from environment mapping."""
    app_env = str(env.get("APP_ENV", "production")).strip().lower() or "production"
    debug = _parse_bool(env.get("APP_DEBUG", "false"))
    port = _parse_port(env.get("APP_PORT", "8080"))

    raw_hosts = env.get("ALLOWED_HOSTS", "localhost")
    allowed_hosts = [item.strip() for item in raw_hosts.split(",") if item.strip()]

    return ServiceConfig(
        app_env=app_env,
        debug=debug,
        port=port,
        allowed_hosts=allowed_hosts,
    )
''',
        },
    },
    "py_retry_timeout_leak": {
        1: {
            "root_cause": (
                "execute_with_retry() failed to validate `timeout_seconds <= 0` before dividing by "
                "`timeout_seconds` (triggering ZeroDivisionError on 0.0) and iterated `range(max_retries)` "
                "instead of `1 + max_retries` 1-based attempts."
            ),
            "updated_source": '''from __future__ import annotations

import time
from typing import Callable, TypeVar

T = TypeVar("T")


def compute_backoff(
    attempt: int,
    base_delay: float = 0.5,
    jitter: float = 0.0,
) -> float:
    """Compute exponential backoff delay in seconds for a 1-based attempt."""
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    delay = base_delay * (2 ** (attempt - 1)) + jitter
    return max(0.0, delay)


def execute_with_retry(
    operation: Callable[[], T],
    max_retries: int = 3,
    timeout_seconds: float = 5.0,
    base_delay: float = 0.0,
) -> tuple[T, int]:
    """Execute operation with retries and per-attempt timeout budget validation."""
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    total_attempts = max_retries + 1

    for attempt in range(1, total_attempts + 1):
        if time.monotonic() > deadline:
            raise TimeoutError("retry deadline exceeded")
        try:
            return operation(), attempt
        except Exception as exc:
            last_error = exc
            if attempt < total_attempts and base_delay > 0:
                time.sleep(compute_backoff(attempt, base_delay=base_delay))

    if last_error is not None:
        raise last_error
    raise RuntimeError("operation failed without exception")
''',
        },
        2: {
            "root_cause": (
                "Added MAX_BACKOFF_SECONDS = 30.0 cap inside compute_backoff() to bound "
                "exponential delay spikes while preserving the exact compute_backoff(attempt, "
                "base_delay=0.5, jitter=0.0) signature."
            ),
            "updated_source": '''from __future__ import annotations

import time
from typing import Callable, TypeVar

T = TypeVar("T")
MAX_BACKOFF_SECONDS = 30.0


def compute_backoff(
    attempt: int,
    base_delay: float = 0.5,
    jitter: float = 0.0,
) -> float:
    """Compute bounded exponential backoff delay in seconds for a 1-based attempt."""
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    delay = base_delay * (2 ** (attempt - 1)) + jitter
    return min(MAX_BACKOFF_SECONDS, max(0.0, delay))


def execute_with_retry(
    operation: Callable[[], T],
    max_retries: int = 3,
    timeout_seconds: float = 5.0,
    base_delay: float = 0.0,
) -> tuple[T, int]:
    """Execute operation with retries and per-attempt timeout budget validation."""
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    total_attempts = max_retries + 1

    for attempt in range(1, total_attempts + 1):
        if time.monotonic() > deadline:
            raise TimeoutError("retry deadline exceeded")
        try:
            return operation(), attempt
        except Exception as exc:
            last_error = exc
            if attempt < total_attempts and base_delay > 0:
                time.sleep(compute_backoff(attempt, base_delay=base_delay))

    if last_error is not None:
        raise last_error
    raise RuntimeError("operation failed without exception")
''',
        },
    },
    "py_csv_unicode_export": {
        1: {
            "root_cause": (
                "format_currency_amount() passed None directly to round() (raising TypeError) "
                "and used IEEE-754 float arithmetic, causing 2.675 -> 2.67 rounding drift; "
                "export_invoices_csv() also added floats directly when computing totals."
            ),
            "updated_source": '''from __future__ import annotations

import csv
import io
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

CSV_COLUMNS = ["invoice_id", "customer", "currency", "amount", "tax", "total"]
_TWO_PLACES = Decimal("0.01")


def _to_decimal(value: float | int | Decimal | str | None) -> Decimal:
    if value is None or value == "":
        return Decimal("0.00")
    return Decimal(str(value))


def format_currency_amount(value: float | int | Decimal | str | None) -> str:
    """Format a monetary value to 2 decimal places using exact Decimal ROUND_HALF_UP."""
    quantized = _to_decimal(value).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
    return f"{quantized:.2f}"


def export_invoices_csv(rows: list[dict[str, Any]]) -> str:
    """Export invoice rows to a UTF-8 CSV string."""
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS)
    writer.writeheader()

    for row in rows:
        amount_dec = _to_decimal(row.get("amount")).quantize(
            _TWO_PLACES, rounding=ROUND_HALF_UP
        )
        tax_dec = _to_decimal(row.get("tax")).quantize(
            _TWO_PLACES, rounding=ROUND_HALF_UP
        )
        total_dec = (amount_dec + tax_dec).quantize(
            _TWO_PLACES, rounding=ROUND_HALF_UP
        )

        writer.writerow(
            {
                "invoice_id": str(row.get("invoice_id", "")),
                "customer": str(row.get("customer", "")),
                "currency": str(row.get("currency", "USD")),
                "amount": f"{amount_dec:.2f}",
                "tax": f"{tax_dec:.2f}",
                "total": f"{total_dec:.2f}",
            }
        )

    return buffer.getvalue()
''',
        },
        2: {
            "root_cause": (
                "Added Unicode NFC normalization and CSV formula-injection neutralization (=, +, -, @) "
                "on text fields while preserving CSV_COLUMNS header order unchanged."
            ),
            "updated_source": '''from __future__ import annotations

import csv
import io
import unicodedata
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

CSV_COLUMNS = ["invoice_id", "customer", "currency", "amount", "tax", "total"]
_TWO_PLACES = Decimal("0.01")
_FORMULA_PREFIXES = ("=", "+", "-", "@")


def _to_decimal(value: float | int | Decimal | str | None) -> Decimal:
    if value is None or value == "":
        return Decimal("0.00")
    return Decimal(str(value))


def _sanitize_text_cell(value: Any) -> str:
    text = unicodedata.normalize("NFC", str(value or ""))
    if text.startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def format_currency_amount(value: float | int | Decimal | str | None) -> str:
    """Format a monetary value to 2 decimal places using exact Decimal ROUND_HALF_UP."""
    quantized = _to_decimal(value).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
    return f"{quantized:.2f}"


def export_invoices_csv(rows: list[dict[str, Any]]) -> str:
    """Export invoice rows to a UTF-8 CSV string."""
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS)
    writer.writeheader()

    for row in rows:
        amount_dec = _to_decimal(row.get("amount")).quantize(
            _TWO_PLACES, rounding=ROUND_HALF_UP
        )
        tax_dec = _to_decimal(row.get("tax")).quantize(
            _TWO_PLACES, rounding=ROUND_HALF_UP
        )
        total_dec = (amount_dec + tax_dec).quantize(
            _TWO_PLACES, rounding=ROUND_HALF_UP
        )

        writer.writerow(
            {
                "invoice_id": _sanitize_text_cell(row.get("invoice_id", "")),
                "customer": _sanitize_text_cell(row.get("customer", "")),
                "currency": _sanitize_text_cell(row.get("currency", "USD")),
                "amount": f"{amount_dec:.2f}",
                "tax": f"{tax_dec:.2f}",
                "total": f"{total_dec:.2f}",
            }
        )

    return buffer.getvalue()
''',
        },
    },
}


def _extract_json_payload(raw_text: str) -> dict[str, str]:
    text = raw_text.strip()
    fence_match = _RE_JSON_FENCE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("LLM response JSON must be an object")
    root_cause = str(parsed.get("root_cause") or "").strip()
    updated_source = str(parsed.get("updated_source") or "")
    if not root_cause or not updated_source:
        raise ValueError("LLM JSON missing required 'root_cause' or 'updated_source'")
    return {"root_cause": root_cause, "updated_source": updated_source}


def invoke_model_for_patch(
    *,
    fixture_id: str,
    turn_index: int,
    variant: Literal["v1", "v2"],
    messages: list[dict[str, str]],
    conversation_id: str,
    effective_mode: Literal["deterministic", "live"],
) -> dict[str, Any]:
    """Call either the live OpenAI-compatible provider or deterministic replay engine.

    In both modes, token counts are derived from actual prompt & completion strings
    (or live provider usage), and a `gen_ai.chat` span is recorded in Sentry.
    """
    model_name = get_configured_model_name()
    scrubbed_messages = [
        {"role": m["role"], "content": scrub_sensitive_text(m["content"])}
        for m in messages
    ]

    if effective_mode == "live":
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        base_url = os.environ.get("OPENAI_BASE_URL", "").strip() or None
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=45.0)
        response = client.chat.completions.create(
            model=model_name,
            messages=scrubbed_messages,  # type: ignore[arg-type]
            temperature=0.1,
        )
        raw_content = response.choices[0].message.content or ""
        parsed = _extract_json_payload(raw_content)
        usage = getattr(response, "usage", None)
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        if in_tok <= 0:
            in_tok = count_messages_tokens(scrubbed_messages)
        if out_tok <= 0:
            out_tok = count_tokens_approx(raw_content)
        return {
            "root_cause": scrub_sensitive_text(parsed["root_cause"]),
            "updated_source": parsed["updated_source"],
            "model_name": getattr(response, "model", None) or model_name,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
        }

    # Deterministic benchmark/sandbox replay mode
    turn_key = 2 if turn_index >= 2 else 1
    fixture_solutions = _DETERMINISTIC_SOLUTIONS.get(fixture_id)
    if not fixture_solutions:
        raise KeyError(f"No deterministic solution defined for fixture {fixture_id}")
    sol = fixture_solutions[turn_key]

    if variant == "v1":
        # v1 emits verbose diagnosis and repeats full context commentary
        root_cause = (
            f"[Baseline Full-Log Analysis | Turn {turn_index}] {sol['root_cause']} "
            f"(Verified after full-repository dump and path retry.)"
        )
    else:
        root_cause = sol["root_cause"]

    completion_payload = {
        "root_cause": root_cause,
        "updated_source": sol["updated_source"],
    }
    completion_str = json.dumps(completion_payload, ensure_ascii=False, indent=2)
    input_tokens = count_messages_tokens(scrubbed_messages)
    output_tokens = count_tokens_approx(completion_str)
    total_tokens = input_tokens + output_tokens

    with model_chat_span(
        model_name=model_name,
        messages=scrubbed_messages,
        conversation_id=conversation_id,
    ) as holder:
        holder["response_text"] = completion_str
        holder["input_tokens"] = input_tokens
        holder["output_tokens"] = output_tokens
        holder["total_tokens"] = total_tokens

    return {
        "root_cause": root_cause,
        "updated_source": sol["updated_source"],
        "model_name": model_name,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }
