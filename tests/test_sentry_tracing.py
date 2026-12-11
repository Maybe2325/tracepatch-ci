from __future__ import annotations

import json
import uuid

import sentry_sdk

from tracepatch.agent import clear_conversation_memory, run_agent
from tracepatch.tracing import (
    agent_invocation_span,
    scrub_sensitive_text,
    sentry_run_context,
    tool_execution_span,
)


def test_sentry_sdk_version_is_3_x() -> None:
    assert sentry_sdk.VERSION.startswith("3.")


def test_v1_and_v2_emit_required_gen_ai_spans_and_conversation_id() -> None:
    clear_conversation_memory()
    conv_id = f"conv-test-{uuid.uuid4().hex[:8]}"

    v1_t1 = run_agent(
        fixture_id="py_pagination_offbyone",
        variant="v1",
        conversation_id=conv_id,
        turn_index=1,
        mode="deterministic",
    )
    v2_t1 = run_agent(
        fixture_id="py_pagination_offbyone",
        variant="v2",
        conversation_id=conv_id,
        turn_index=1,
        mode="deterministic",
    )
    v2_t2 = run_agent(
        fixture_id="py_pagination_offbyone",
        variant="v2",
        conversation_id=conv_id,
        turn_index=2,
        followup_prompt="Add optional clamp_page=False while keeping defaults identical.",
        mode="deterministic",
    )

    for res in (v1_t1, v2_t1, v2_t2):
        assert res.trace_id
        ops = {sp.op for sp in res.spans}
        assert "gen_ai.invoke_agent" in ops
        assert "gen_ai.chat" in ops
        assert "gen_ai.execute_tool" in ops

        # Every GenAI span must carry the shared conversation ID
        for sp in res.spans:
            if sp.op.startswith("gen_ai."):
                assert sp.attributes.get("gen_ai.conversation.id") == conv_id

        # Spans must be sorted chronologically with non-negative offset_ms
        offsets = [sp.offset_ms for sp in res.spans]
        assert offsets == sorted(offsets)
        assert all(off >= 0.0 for off in offsets)


def test_v1_broken_tool_call_records_error_span_and_captured_exception() -> None:
    clear_conversation_memory()
    res = run_agent(
        fixture_id="py_retry_timeout_leak",
        variant="v1",
        turn_index=1,
        mode="deterministic",
    )
    assert res.metrics.broken_tool_calls >= 1
    assert len(res.captured_errors) >= 1

    error_spans = [
        sp
        for sp in res.spans
        if sp.op == "gen_ai.execute_tool" and sp.status != "ok"
    ]
    assert len(error_spans) == 1
    err_span = error_spans[0]
    # Sentry SDK 3.1.0 streamed SpanStatus.ERROR serializes as "error"
    assert err_span.status == "error"
    assert err_span.attributes.get("error.type") == "ToolPathResolutionError"

    err_event = res.captured_errors[0]
    assert err_event.event_id
    assert err_event.exception_type == "ToolPathResolutionError"
    assert err_event.tool_name == "inspect_repo_source"
    assert err_event.span_id == err_span.span_id


def test_pii_and_secrets_are_scrubbed_from_all_spans_and_errors() -> None:
    raw_secret_sk = "sk-ci-dummysecret123456"
    raw_gh = "ghp_ExampleSecretToken9876543210"
    raw_dsn = "https://dummykey123456@o12345.ingest.sentry.io/67890"
    raw_email = "ci-bot@acme-internal.example"

    text_with_secrets = (
        f"Authorization: Bearer {raw_secret_sk}\n"
        f"GITHUB_TOKEN={raw_gh}\n"
        f"SENTRY_DSN={raw_dsn}\n"
        f"Committer: {raw_email}\n"
    )
    scrubbed = scrub_sensitive_text(text_with_secrets)
    assert raw_secret_sk not in scrubbed
    assert raw_gh not in scrubbed
    assert raw_dsn not in scrubbed
    assert raw_email not in scrubbed
    assert "[REDACTED]" in scrubbed

    # End-to-end check inside Sentry spans & captured error events
    with sentry_run_context(
        release="tracepatch-ci@v1-baseline",
        conversation_id="conv-scrub-check",
    ) as recorder:
        with agent_invocation_span(
            agent_name="tracepatch-ci-v1",
            variant="v1",
            conversation_id="conv-scrub-check",
            available_tools=["slice_ci_log"],
            turn_index=1,
        ):
            try:
                with tool_execution_span(
                    "slice_ci_log",
                    {
                        "auth": f"Bearer {raw_secret_sk}",
                        "dsn": raw_dsn,
                        "email": raw_email,
                    },
                    conversation_id="conv-scrub-check",
                ) as sp:
                    sp.set_output(text_with_secrets)
                    raise RuntimeError(f"Failed with {raw_secret_sk} and {raw_email}")
            except RuntimeError:
                pass

    serialized_spans = json.dumps(recorder.spans)
    serialized_errors = json.dumps(recorder.captured_errors)
    for secret in (raw_secret_sk, raw_gh, raw_dsn, raw_email):
        assert secret not in serialized_spans
        assert secret not in serialized_errors

    # Also verify full fixture run scrubs the dummy secrets embedded in ci_failure.log
    v1_res = run_agent(
        fixture_id="py_pagination_offbyone",
        variant="v1",
        turn_index=1,
        mode="deterministic",
    )
    dump = v1_res.model_dump_json()
    assert raw_secret_sk not in dump
    assert raw_dsn not in dump
    assert raw_email not in dump
