from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config_loader import parse_service_config


def test_parse_false_debug_string_is_falsy() -> None:
    cfg = parse_service_config({"APP_DEBUG": "false", "APP_PORT": "8080"})
    assert cfg.debug is False
    assert cfg.port == 8080
    assert isinstance(cfg.port, int)


def test_parse_boolean_variants() -> None:
    assert parse_service_config({"APP_DEBUG": "0"}).debug is False
    assert parse_service_config({"APP_DEBUG": "no"}).debug is False
    assert parse_service_config({"APP_DEBUG": "true"}).debug is True
    assert parse_service_config({"APP_DEBUG": "1"}).debug is True


def test_parse_rejects_invalid_port_values() -> None:
    for invalid in ("not-a-port", "8080.5", "0", "-1", "70000", ""):
        with pytest.raises(ValueError):
            parse_service_config({"APP_PORT": invalid})


def test_parse_rejects_invalid_debug_flag() -> None:
    with pytest.raises(ValueError):
        parse_service_config({"APP_DEBUG": "maybe"})
