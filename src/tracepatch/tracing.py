from __future__ import annotations

import json
import os
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator

import sentry_sdk
import sentry_sdk.ai
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.integrations.openai import OpenAIIntegration
from sentry_sdk.traces import SpanStatus
from sentry_sdk.transport import HttpTransport, Transport

LOCAL_FALLBACK_DSN = "https://local@example.ingest.sentry.io/1"

_RE_SENTRY_DSN = re.compile(
    r"https?://[A-Za-z0-9_.\-:]+@[A-Za-z0-9_.\-]*sentry\.io(?::\d+)?/\d+",
    re.IGNORECASE,
)
_RE_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+=]+", re.IGNORECASE)
_RE_SK_TOKEN = re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}\b")
_RE_GH_TOKEN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{12,})\b"
)
_RE_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_RE_ENV_SECRET = re.compile(
    r"((?:OPENAI_API_KEY|SENTRY_DSN|JUDGE_PASSCODE|API_KEY|SECRET_KEY|ACCESS_TOKEN)\s*[:=]\s*)([^\s\"'\x1b]+)",
    re.IGNORECASE,
)


def scrub_sensitive_text(text: str) -> str:
    """Scrub Bearer tokens, API keys, GitHub PATs, Sentry DSNs, and emails."""
    if not text:
        return text
    cleaned = _RE_SENTRY_DSN.sub("[REDACTED]", text)
    cleaned = _RE_BEARER.sub(r"\1[REDACTED]", cleaned)
    cleaned = _RE_SK_TOKEN.sub("[REDACTED]", cleaned)
    cleaned = _RE_GH_TOKEN.sub("[REDACTED]", cleaned)
    cleaned = _RE_ENV_SECRET.sub(r"\1[REDACTED]", cleaned)
    cleaned = _RE_EMAIL.sub("[REDACTED]", cleaned)
    return cleaned


def scrub_recursive(value: Any) -> Any:
    """Recursively scrub strings inside nested structures."""
    if isinstance(value, str):
        return scrub_sensitive_text(value)
    if isinstance(value, list):
        return [scrub_recursive(item) for item in value]
    if isinstance(value, tuple):
        return [scrub_recursive(item) for item in value]
    if isinstance(value, dict):
        return {str(k): scrub_recursive(v) for k, v in value.items()}
    return value


def count_tokens_approx(text: str) -> int:
    """Deterministic ~4 chars/token approximation over actual text."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def count_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate prompt token count over actual chat message payloads."""
    total = 0
    for msg in messages:
        content = msg.get("content") or ""
        role = msg.get("role") or ""
        total += count_tokens_approx(str(role)) + count_tokens_approx(str(content)) + 4
    return max(1, total) if messages else 0


def _to_sentry_primitive(value: Any) -> str | int | float | bool | list[Any]:
    """Normalize any value into a Sentry 3.x valid primitive or flat list of primitives."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        return scrub_sensitive_text(value)
    if isinstance(value, list):
        if not value:
            return []
        if all(type(item) is str for item in value):
            return [scrub_sensitive_text(item) for item in value]
        first_type = type(value[0])
        if first_type in (int, float, bool) and all(
            type(item) is first_type for item in value
        ):
            return list(value)
    serialized = json.dumps(scrub_recursive(value), ensure_ascii=False, default=str)
    return scrub_sensitive_text(serialized)


def safe_set_attribute(span: Any, key: str, value: Any) -> None:
    """Set a scrubbed, Sentry 3.x type-safe attribute on a span."""
    if span is None or value is None:
        return
    normalized = _to_sentry_primitive(value)
    span.set_attribute(key, normalized)
    if key != "tracepatch.pii_scrubbed_count":
        redacted_hits = (
            normalized.count("[REDACTED]")
            if isinstance(normalized, str)
            else sum(
                item.count("[REDACTED]")
                for item in normalized
                if isinstance(item, str)
            )
            if isinstance(normalized, list)
            else 0
        )
        if redacted_hits > 0:
            existing = 0
            if hasattr(span, "get_attributes"):
                raw_existing = (span.get_attributes() or {}).get(
                    "tracepatch.pii_scrubbed_count"
                )
                existing_val = _unwrap_attribute_value(raw_existing)
                if isinstance(existing_val, int):
                    existing = existing_val
            span.set_attribute("tracepatch.pii_scrubbed_count", existing + redacted_hits)


def _unwrap_attribute_value(raw_val: Any) -> Any:
    """Unwrap Sentry v2 envelope typed attributes {'value': v, 'type': t}."""
    if isinstance(raw_val, dict) and "value" in raw_val and "type" in raw_val:
        return raw_val["value"]
    return raw_val


@dataclass
class TraceRecorder:
    """Thread-safe collector for real Sentry SDK 3.x envelopes emitted during a run."""

    trace_id: str = ""
    spans: list[dict[str, Any]] = field(default_factory=list)
    captured_errors: list[dict[str, Any]] = field(default_factory=list)
    sentry_cloud_forwarded: bool = False
    _raw_spans: list[dict[str, Any]] = field(default_factory=list)
    _raw_events: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def record_envelope(self, envelope: Any) -> None:
        with self._lock:
            for item in envelope:
                item_type = getattr(item, "type", None)
                payload_bytes = item.payload.get_bytes()
                try:
                    payload = json.loads(payload_bytes.decode("utf-8"))
                except Exception:
                    continue

                if item_type == "span":
                    items = payload.get("items") or []
                    for span_item in items:
                        if isinstance(span_item, dict):
                            self._raw_spans.append(span_item)
                elif item_type == "event":
                    if isinstance(payload, dict):
                        self._raw_events.append(payload)

    def finalize(self) -> None:
        with self._lock:
            normalized_spans: list[dict[str, Any]] = []
            span_by_id: dict[str, dict[str, Any]] = {}

            for raw in self._raw_spans:
                raw_attrs = raw.get("attributes") or {}
                clean_attrs: dict[str, Any] = {
                    k: _unwrap_attribute_value(v) for k, v in raw_attrs.items()
                }
                start_ts = float(raw.get("start_timestamp") or 0.0)
                end_ts = float(raw.get("end_timestamp") or start_ts)
                duration_ms = round(max(0.0, (end_ts - start_ts) * 1000.0), 3)
                span_record: dict[str, Any] = {
                    "trace_id": raw.get("trace_id") or "",
                    "span_id": raw.get("span_id") or "",
                    "parent_span_id": raw.get("parent_span_id"),
                    "is_segment": bool(raw.get("is_segment", False)),
                    "op": clean_attrs.get("sentry.op") or "",
                    "name": raw.get("name") or "",
                    "status": raw.get("status") or SpanStatus.OK.value,
                    "start_timestamp": start_ts,
                    "end_timestamp": end_ts,
                    "duration_ms": duration_ms,
                    "offset_ms": 0.0,
                    "attributes": clean_attrs,
                }
                normalized_spans.append(span_record)
                if span_record["span_id"]:
                    span_by_id[span_record["span_id"]] = span_record

            normalized_spans.sort(
                key=lambda s: (
                    s["start_timestamp"],
                    0 if s["is_segment"] else 1,
                    s["span_id"],
                )
            )

            if normalized_spans:
                segment_spans = [s for s in normalized_spans if s["is_segment"]]
                baseline_start = (
                    segment_spans[0]["start_timestamp"]
                    if segment_spans
                    else normalized_spans[0]["start_timestamp"]
                )
                for s in normalized_spans:
                    s["offset_ms"] = round(
                        max(0.0, (s["start_timestamp"] - baseline_start) * 1000.0), 3
                    )
                if not self.trace_id:
                    self.trace_id = (
                        segment_spans[0]["trace_id"]
                        if segment_spans
                        else normalized_spans[0]["trace_id"]
                    )

            captured_errors: list[dict[str, Any]] = []
            for ev in self._raw_events:
                trace_ctx = (ev.get("contexts") or {}).get("trace") or {}
                if not self.trace_id and trace_ctx.get("trace_id"):
                    self.trace_id = trace_ctx["trace_id"]
                span_id = trace_ctx.get("span_id")
                linked_span = span_by_id.get(span_id or "")
                exc_values = (ev.get("exception") or {}).get("values") or []
                first_exc = exc_values[0] if exc_values else {}
                tool_name = None
                if linked_span is not None:
                    tool_name = linked_span["attributes"].get(SPANDATA.GEN_AI_TOOL_NAME)
                if not tool_name:
                    tool_name = (ev.get("tags") or {}).get("tool.name")

                captured_errors.append(
                    {
                        "event_id": ev.get("event_id") or "",
                        "exception_type": first_exc.get("type") or "Exception",
                        "message": scrub_sensitive_text(
                            str(first_exc.get("value") or ev.get("message") or "")
                        ),
                        "tool_name": tool_name,
                        "span_id": span_id,
                    }
                )

            self.spans = normalized_spans
            self.captured_errors = captured_errors


class TeeRecordingTransport(Transport):
    """Sentry 3.x Transport that records envelopes locally and optionally tees to Sentry Cloud."""

    def __init__(
        self,
        options: dict[str, Any] | None = None,
        *,
        recorder: TraceRecorder,
        forward_to_cloud: bool = False,
    ) -> None:
        super().__init__(options)
        self.recorder = recorder
        self._http_transport: HttpTransport | None = None
        if forward_to_cloud and options and options.get("dsn"):
            self._http_transport = HttpTransport(options)
            self.recorder.sentry_cloud_forwarded = True

    def capture_envelope(self, envelope: Any) -> None:
        self.recorder.record_envelope(envelope)
        if self._http_transport is not None:
            try:
                self._http_transport.capture_envelope(envelope)
            except Exception:
                self.recorder.sentry_cloud_forwarded = False

    def flush(self, timeout: float, callback: Any = None) -> None:
        if self._http_transport is not None:
            try:
                self._http_transport.flush(timeout=timeout, callback=callback)
            except Exception:
                self.recorder.sentry_cloud_forwarded = False

    def kill(self) -> None:
        if self._http_transport is not None:
            try:
                self._http_transport.kill()
            except Exception:
                pass


def _before_send_event(event: dict[str, Any], _hint: Any) -> dict[str, Any]:
    """Scrub sensitive tokens, DSNs, and emails from captured error events."""
    return scrub_recursive(event)


def _before_send_span(span_json: dict[str, Any], _hint: Any) -> dict[str, Any]:
    """Scrub attributes and fill missing token counts on live OpenAIIntegration spans."""
    attrs = dict(span_json.get("attributes") or {})
    cleaned_attrs: dict[str, Any] = {}
    for k, v in attrs.items():
        if isinstance(v, str):
            cleaned_attrs[k] = scrub_sensitive_text(v)
        elif isinstance(v, list) and all(type(item) is str for item in v):
            cleaned_attrs[k] = [scrub_sensitive_text(item) for item in v]
        else:
            cleaned_attrs[k] = v

    if cleaned_attrs.get("sentry.op") == OP.GEN_AI_CHAT:
        in_tok = cleaned_attrs.get(SPANDATA.GEN_AI_USAGE_INPUT_TOKENS)
        out_tok = cleaned_attrs.get(SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS)
        if not isinstance(in_tok, int) or in_tok <= 0:
            req_msgs = str(cleaned_attrs.get(SPANDATA.GEN_AI_REQUEST_MESSAGES) or "")
            sys_inst = str(cleaned_attrs.get(SPANDATA.GEN_AI_SYSTEM_INSTRUCTIONS) or "")
            in_tok = count_tokens_approx(sys_inst + req_msgs)
            cleaned_attrs[SPANDATA.GEN_AI_USAGE_INPUT_TOKENS] = in_tok
        if not isinstance(out_tok, int) or out_tok <= 0:
            resp_txt = str(cleaned_attrs.get(SPANDATA.GEN_AI_RESPONSE_TEXT) or "")
            out_tok = count_tokens_approx(resp_txt)
            cleaned_attrs[SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS] = out_tok
        total_tok = cleaned_attrs.get(SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS)
        if not isinstance(total_tok, int) or total_tok <= 0:
            cleaned_attrs[SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS] = int(in_tok) + int(out_tok)

    updated = dict(span_json)
    updated["name"] = scrub_sensitive_text(str(span_json.get("name") or ""))
    updated["attributes"] = cleaned_attrs
    return updated


@contextmanager
def sentry_run_context(
    *,
    release: str,
    conversation_id: str,
    environment: str | None = None,
) -> Iterator[TraceRecorder]:
    """Run an agent invocation inside an isolated Sentry 3.1.0 Client & TraceRecorder."""
    env_dsn = os.environ.get("SENTRY_DSN", "").strip()
    forward_to_cloud = bool(env_dsn)
    effective_dsn = env_dsn if forward_to_cloud else LOCAL_FALLBACK_DSN
    effective_env = (
        environment or os.environ.get("SENTRY_ENVIRONMENT", "").strip() or "development"
    )

    recorder = TraceRecorder()

    class _BoundTeeTransport(TeeRecordingTransport):
        def __init__(self, options: dict[str, Any] | None = None) -> None:
            super().__init__(
                options,
                recorder=recorder,
                forward_to_cloud=forward_to_cloud,
            )

    client = sentry_sdk.Client(
        dsn=effective_dsn,
        release=release,
        environment=effective_env,
        traces_sample_rate=1.0,
        transport=_BoundTeeTransport,
        integrations=[OpenAIIntegration()],
        data_collection={
            "gen_ai": {"inputs": True, "outputs": True},
            "stack_frame_variables": {
                "mode": "denylist",
                "terms": [
                    "api_key",
                    "dsn",
                    "secret",
                    "passcode",
                    "token",
                    "authorization",
                ],
            },
        },
        before_send=_before_send_event,
        before_send_span=_before_send_span,
    )

    with sentry_sdk.isolation_scope() as iso_scope:
        iso_scope.set_client(client)
        with sentry_sdk.new_scope():
            sentry_sdk.traces.new_trace()
            sentry_sdk.ai.set_conversation_id(conversation_id)
            try:
                yield recorder
            finally:
                client.close(timeout=3.0)
                recorder.finalize()


@contextmanager
def agent_invocation_span(
    *,
    agent_name: str,
    variant: str,
    conversation_id: str,
    available_tools: list[str],
    turn_index: int = 1,
) -> Iterator[Any]:
    """Emit root gen_ai.invoke_agent span following Sentry 3.x span conventions."""
    sentry_sdk.ai.set_conversation_id(conversation_id)
    attrs: dict[str, Any] = {
        "sentry.op": OP.GEN_AI_INVOKE_AGENT,
        SPANDATA.GEN_AI_OPERATION_NAME: "invoke_agent",
        SPANDATA.GEN_AI_AGENT_NAME: agent_name,
        SPANDATA.GEN_AI_CONVERSATION_ID: conversation_id,
        SPANDATA.GEN_AI_REQUEST_AVAILABLE_TOOLS: json.dumps(available_tools),
        "agent.variant": variant,
        "agent.turn_index": turn_index,
    }
    with sentry_sdk.start_span(name=f"invoke_agent {agent_name}", attributes=attrs) as span:
        yield span


@dataclass
class ToolSpanHandle:
    span: Any

    def set_output(self, output: Any) -> None:
        safe_set_attribute(self.span, SPANDATA.GEN_AI_TOOL_OUTPUT, output)


@contextmanager
def tool_execution_span(
    tool_name: str,
    tool_input: dict[str, Any],
    *,
    conversation_id: str | None = None,
) -> Iterator[ToolSpanHandle]:
    """Emit gen_ai.execute_tool span, capturing and linking exceptions to Sentry."""
    attrs: dict[str, Any] = {
        "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
        SPANDATA.GEN_AI_OPERATION_NAME: "execute_tool",
        SPANDATA.GEN_AI_TOOL_NAME: tool_name,
        SPANDATA.GEN_AI_TOOL_INPUT: _to_sentry_primitive(tool_input),
    }
    if conversation_id:
        attrs[SPANDATA.GEN_AI_CONVERSATION_ID] = conversation_id

    with sentry_sdk.start_span(name=f"execute_tool {tool_name}", attributes=attrs) as span:
        handle = ToolSpanHandle(span=span)
        try:
            yield handle
        except Exception as exc:
            # Sentry 3.1.0 streamed Span.status strictly validates against {"ok", "error"}
            span.status = SpanStatus.ERROR.value
            safe_set_attribute(span, "error.type", type(exc).__name__)
            safe_set_attribute(span, "error.message", str(exc))
            with sentry_sdk.new_scope() as err_scope:
                err_scope.set_tag("tool.name", tool_name)
                sentry_sdk.capture_exception(exc)
            raise


@contextmanager
def model_chat_span(
    *,
    model_name: str,
    messages: list[dict[str, str]],
    conversation_id: str,
    provider_name: str = "tracepatch-deterministic",
) -> Iterator[dict[str, Any]]:
    """Emit gen_ai.chat span for deterministic replay mode matching OpenAIIntegration attributes."""
    attrs: dict[str, Any] = {
        "sentry.op": OP.GEN_AI_CHAT,
        SPANDATA.GEN_AI_OPERATION_NAME: "chat",
        SPANDATA.GEN_AI_PROVIDER_NAME: provider_name,
        SPANDATA.GEN_AI_REQUEST_MODEL: model_name,
        SPANDATA.GEN_AI_CONVERSATION_ID: conversation_id,
        SPANDATA.GEN_AI_REQUEST_MESSAGES: _to_sentry_primitive(messages),
    }
    result_holder: dict[str, Any] = {}
    with sentry_sdk.start_span(name=f"chat {model_name}", attributes=attrs) as span:
        try:
            yield result_holder
        finally:
            response_text = str(result_holder.get("response_text") or "")
            input_tokens = int(
                result_holder.get("input_tokens") or count_messages_tokens(messages)
            )
            output_tokens = int(
                result_holder.get("output_tokens") or count_tokens_approx(response_text)
            )
            total_tokens = int(
                result_holder.get("total_tokens") or (input_tokens + output_tokens)
            )
            safe_set_attribute(span, SPANDATA.GEN_AI_RESPONSE_MODEL, model_name)
            safe_set_attribute(
                span,
                SPANDATA.GEN_AI_RESPONSE_TEXT,
                [{"role": "assistant", "content": response_text}],
            )
            safe_set_attribute(span, SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, input_tokens)
            safe_set_attribute(span, SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, output_tokens)
            safe_set_attribute(span, SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS, total_tokens)
