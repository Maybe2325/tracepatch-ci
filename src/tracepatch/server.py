from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Literal

import sentry_sdk
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from tracepatch.agent import CompareResponse, RunResult, compare_variants, run_agent
from tracepatch.fixtures import PROJECT_ROOT, list_fixtures
from tracepatch.llm import get_configured_model_name, resolve_effective_mode

WEB_DIR = PROJECT_ROOT / "web"


class SlidingWindowRateLimiter:
    """Lightweight in-memory per-IP sliding-window rate limiter."""

    def __init__(self, max_requests: int = 30, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check_and_record(self, client_ip: str) -> None:
        limit = int(os.environ.get("TRACEPATCH_RATE_LIMIT", self.max_requests))
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets[client_ip]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                raise HTTPException(
                    status_code=429,
                    detail="Rate limit exceeded. Please wait before issuing more runs.",
                )
            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter()


class RunRequest(BaseModel):
    fixture_id: str
    variant: Literal["v1", "v2"] = "v2"
    conversation_id: str | None = None
    turn_index: int = Field(default=1, ge=1, le=20)
    followup_prompt: str | None = None
    custom_ci_log: str | None = None
    mode: Literal["auto", "deterministic", "live"] = "auto"
    judge_passcode: str | None = None


class CompareRequest(BaseModel):
    fixture_id: str
    conversation_id: str | None = None
    turn_index: int = Field(default=1, ge=1, le=20)
    followup_prompt: str | None = None
    custom_ci_log: str | None = None
    mode: Literal["auto", "deterministic", "live"] = "auto"
    judge_passcode: str | None = None


def _get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "local"


def _enforce_live_passcode(
    *,
    requested_mode: str,
    header_passcode: str | None,
    body_passcode: str | None,
) -> Literal["deterministic", "live"]:
    try:
        effective = resolve_effective_mode(requested_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    required_passcode = os.environ.get("JUDGE_PASSCODE", "").strip()
    if effective == "live" and required_passcode:
        supplied = (header_passcode or body_passcode or "").strip()
        if supplied != required_passcode:
            raise HTTPException(
                status_code=403,
                detail="Valid X-Judge-Passcode is required for live LLM execution.",
            )
    return effective


def create_app() -> FastAPI:
    app = FastAPI(
        title="TracePatch CI API",
        version="0.2.0",
        description="Sentry Agent Tracing instrumented CI failure diagnosis & patch verification API.",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        api_key_set = bool(os.environ.get("OPENAI_API_KEY", "").strip())
        sentry_dsn_set = bool(os.environ.get("SENTRY_DSN", "").strip())
        passcode_required = bool(os.environ.get("JUDGE_PASSCODE", "").strip())
        default_mode = resolve_effective_mode("auto")
        return {
            "status": "ok",
            "sentry_sdk_version": sentry_sdk.VERSION,
            "sentry_cloud_configured": sentry_dsn_set,
            "sentry_cloud_enabled": sentry_dsn_set,
            "llm_live_configured": api_key_set,
            "default_mode": default_mode,
            "llm_mode": default_mode,
            "model_name": get_configured_model_name(),
            "judge_passcode_required": passcode_required,
            "fixture_count": len(list_fixtures()),
        }

    @app.get("/api/fixtures")
    def fixtures_list() -> dict[str, Any]:
        items = [f.to_public_dict() for f in list_fixtures()]
        return {"fixtures": items}

    @app.post("/api/run", response_model=RunResult)
    def post_run(
        payload: RunRequest,
        request: Request,
        x_judge_passcode: str | None = Header(default=None),
    ) -> RunResult:
        rate_limiter.check_and_record(_get_client_ip(request))
        effective_mode = _enforce_live_passcode(
            requested_mode=payload.mode,
            header_passcode=x_judge_passcode,
            body_passcode=payload.judge_passcode,
        )
        try:
            return run_agent(
                fixture_id=payload.fixture_id,
                variant=payload.variant,
                conversation_id=payload.conversation_id,
                turn_index=payload.turn_index,
                followup_prompt=payload.followup_prompt,
                custom_ci_log=payload.custom_ci_log,
                mode=effective_mode,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/compare", response_model=CompareResponse)
    def post_compare(
        payload: CompareRequest,
        request: Request,
        x_judge_passcode: str | None = Header(default=None),
    ) -> CompareResponse:
        rate_limiter.check_and_record(_get_client_ip(request))
        effective_mode = _enforce_live_passcode(
            requested_mode=payload.mode,
            header_passcode=x_judge_passcode,
            body_passcode=payload.judge_passcode,
        )
        try:
            return compare_variants(
                fixture_id=payload.fixture_id,
                conversation_id=payload.conversation_id,
                turn_index=payload.turn_index,
                followup_prompt=payload.followup_prompt,
                custom_ci_log=payload.custom_ci_log,
                mode=effective_mode,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if WEB_DIR.is_dir() and (WEB_DIR / "index.html").is_file():
        app.mount(
            "/",
            StaticFiles(directory=str(WEB_DIR), html=True),
            name="web",
        )

    return app


app = create_app()
