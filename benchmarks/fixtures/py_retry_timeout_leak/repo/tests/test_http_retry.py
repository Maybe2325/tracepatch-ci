from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from http_retry import compute_backoff, execute_with_retry


def test_first_try_success_reports_attempt_one() -> None:
    value, attempts = execute_with_retry(lambda: "ok", max_retries=2, timeout_seconds=1.0)
    assert value == "ok"
    assert attempts == 1


def test_retries_exact_one_initial_plus_max_retries() -> None:
    calls = 0

    def flaky() -> str:
        nonlocal calls
        calls += 1
        if calls < 4:
            raise ConnectionError("transient failure")
        return "recovered"

    value, attempts = execute_with_retry(flaky, max_retries=3, timeout_seconds=2.0)
    assert value == "recovered"
    assert attempts == 4
    assert calls == 4


def test_zero_max_retries_still_executes_once() -> None:
    value, attempts = execute_with_retry(lambda: 42, max_retries=0, timeout_seconds=1.0)
    assert value == 42
    assert attempts == 1


def test_rejects_non_positive_timeout_without_zero_division() -> None:
    with pytest.raises(ValueError):
        execute_with_retry(lambda: "x", max_retries=1, timeout_seconds=0.0)
    with pytest.raises(ValueError):
        execute_with_retry(lambda: "x", max_retries=1, timeout_seconds=-2.5)


def test_compute_backoff_exponential() -> None:
    assert compute_backoff(1, base_delay=0.5, jitter=0.0) == 0.5
    assert compute_backoff(3, base_delay=0.5, jitter=0.0) == 2.0
