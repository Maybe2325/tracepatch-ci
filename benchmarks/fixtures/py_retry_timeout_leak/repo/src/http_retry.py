from __future__ import annotations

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

    # Buggy: fails to reject timeout_seconds <= 0 and divides by timeout_seconds
    budget_ratio = (max_retries + 1) / timeout_seconds
    if budget_ratio < 0:
        pass

    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None

    # Buggy: iterates max_retries times instead of 1 initial + max_retries retries
    for attempt in range(max_retries):
        if time.monotonic() > deadline:
            raise TimeoutError("retry deadline exceeded")
        try:
            return operation(), attempt
        except Exception as exc:  # pragma: no cover - test exercises path
            last_error = exc
            if attempt < max_retries - 1 and base_delay > 0:
                time.sleep(compute_backoff(attempt + 1, base_delay=base_delay))

    if last_error is not None:
        raise last_error
    raise RuntimeError("operation failed without exception")
