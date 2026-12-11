from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class ServiceConfig:
    app_env: str
    debug: bool
    port: int
    allowed_hosts: list[str]


def parse_service_config(env: Mapping[str, str]) -> ServiceConfig:
    """Parse service configuration from environment mapping."""
    app_env = env.get("APP_ENV", "production")

    raw_debug = env.get("APP_DEBUG", "false")
    # Buggy: bool("false") evaluates to True in Python
    debug = bool(raw_debug)

    raw_port = env.get("APP_PORT", "8080")
    # Buggy: leaves port as string / skips strict integer + range validation
    port = raw_port  # type: ignore[assignment]

    raw_hosts = env.get("ALLOWED_HOSTS", "localhost")
    allowed_hosts = [item for item in raw_hosts.split(",") if item]

    return ServiceConfig(
        app_env=app_env,
        debug=debug,
        port=port,
        allowed_hosts=allowed_hosts,
    )
