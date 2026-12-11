from __future__ import annotations

import threading
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from tracepatch.fixtures import FixtureSpec, get_fixture
from tracepatch.llm import (
    estimate_cost_usd,
    get_configured_model_name,
    invoke_model_for_patch,
    resolve_effective_mode,
)
from tracepatch.tools import (
    ToolPathResolutionError,
    extract_failure_hint,
    inspect_repo_source,
    slice_ci_log,
    synthesize_patch_diff,
    verify_patch_sandbox,
)
from tracepatch.tracing import (
    agent_invocation_span,
    scrub_sensitive_text,
    sentry_run_context,
    tool_execution_span,
)

AVAILABLE_TOOLS = [
    "slice_ci_log",
    "inspect_repo_source",
    "synthesize_patch_diff",
    "verify_patch_sandbox",
]

_CONVERSATION_LOCK = threading.Lock()
CONVERSATION_MEMORY: dict[tuple[str, str], list[dict[str, Any]]] = {}


class SandboxVerification(BaseModel):
    passed: bool
    exit_code: int
    command: str
    stdout: str
    pre_patch_failed: bool


class RunMetrics(BaseModel):
    duration_ms: float
    input_tokens: int
    output_tokens: int
    total_tokens: int
    estimated_cost_usd: float
    llm_calls: int
    tool_calls: int
    broken_tool_calls: int
    span_count: int


class SpanRecord(BaseModel):
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    is_segment: bool
    op: str
    name: str
    status: str
    start_timestamp: float
    end_timestamp: float
    duration_ms: float
    offset_ms: float
    attributes: dict[str, Any] = Field(default_factory=dict)


class CapturedError(BaseModel):
    event_id: str
    exception_type: str
    message: str
    tool_name: str | None = None
    span_id: str | None = None


class RunResult(BaseModel):
    run_id: str
    variant: Literal["v1", "v2"]
    release: str
    fixture_id: str
    conversation_id: str
    turn_index: int
    llm_mode: Literal["deterministic", "live"]
    model_name: str
    sentry_cloud_forwarded: bool
    trace_id: str
    root_cause: str
    patch_diff: str
    sandbox_verification: SandboxVerification
    metrics: RunMetrics
    spans: list[SpanRecord]
    captured_errors: list[CapturedError]


class ComparisonSummary(BaseModel):
    input_token_reduction_pct: float
    total_token_reduction_pct: float
    broken_tools_eliminated: int
    latency_delta_ms: float
    cost_reduction_pct: float
    both_verified_in_sandbox: bool


class CompareResponse(BaseModel):
    fixture_id: str
    conversation_id: str
    v1: RunResult
    v2: RunResult
    comparison: ComparisonSummary


def clear_conversation_memory() -> None:
    with _CONVERSATION_LOCK:
        CONVERSATION_MEMORY.clear()


def _get_cached_turns(conversation_id: str, variant: str) -> list[dict[str, Any]]:
    with _CONVERSATION_LOCK:
        return list(CONVERSATION_MEMORY.get((conversation_id, variant), []))


def _append_cached_turn(
    conversation_id: str, variant: str, turn_data: dict[str, Any]
) -> None:
    with _CONVERSATION_LOCK:
        CONVERSATION_MEMORY.setdefault((conversation_id, variant), []).append(turn_data)


def _build_v1_messages(
    *,
    fixture: FixtureSpec,
    raw_log_slice: str,
    full_inspect: dict[str, Any],
    turn_index: int,
    followup_prompt: str | None,
    prior_turns: list[dict[str, Any]],
) -> list[dict[str, str]]:
    siblings_block = "\n\n".join(
        f"--- {path} ---\n{content}"
        for path, content in (full_inspect.get("sibling_files") or {}).items()
    )
    history_text = ""
    if prior_turns:
        history_text = "\n\nPrevious Turn History:\n" + "\n".join(
            f"[Turn {t['turn_index']}] diagnosis={t['root_cause']}\n"
            f"Previous code:\n{t['updated_source']}"
            for t in prior_turns
        )

    followup_text = (
        f"\nFollow-up Request (Turn {turn_index}): {followup_prompt}"
        if followup_prompt
        else ""
    )

    user_prompt = (
        f"Diagnose CI failure for fixture `{fixture.id}` (`{fixture.target_file}`).\n"
        f"Return strict JSON with keys `root_cause` and `updated_source` (complete file).\n"
        f"{followup_text}\n"
        f"{history_text}\n\n"
        f"=== FULL RAW CI LOG ===\n{scrub_sensitive_text(raw_log_slice)}\n\n"
        f"=== FULL SOURCE ({full_inspect['file_path']}) ===\n{full_inspect['snippet']}\n\n"
        f"=== FULL TEST FILES ===\n{siblings_block}"
    )
    return [
        {
            "role": "system",
            "content": (
                "You are TracePatch CI v1. Analyze the full CI log and repository files, "
                "identify the root cause, and output JSON `{root_cause, updated_source}`."
            ),
        },
        {"role": "user", "content": user_prompt},
    ]


def _build_v2_messages(
    *,
    fixture: FixtureSpec,
    compact_log: str | None,
    ast_inspect: dict[str, Any] | None,
    turn_index: int,
    followup_prompt: str | None,
    prior_turns: list[dict[str, Any]],
) -> list[dict[str, str]]:
    if turn_index >= 2 and prior_turns:
        latest = prior_turns[-1]
        user_prompt = (
            f"Follow-up refinement (Turn {turn_index}) for `{fixture.target_file}`.\n"
            f"Cached diagnosis: {latest['root_cause']}\n"
            f"Request: {followup_prompt or fixture.suggested_followup}\n\n"
            f"Current verified source:\n{latest['updated_source']}\n\n"
            f"Return concise JSON `{{\"root_cause\": ..., \"updated_source\": ...}}` "
            f"preserving existing passing behavior."
        )
    else:
        assert compact_log is not None and ast_inspect is not None
        followup_note = (
            f"\nFollow-up requirement: {followup_prompt}" if followup_prompt else ""
        )
        user_prompt = (
            f"Fix `{fixture.target_file}` ({fixture.failing_test}).{followup_note}\n\n"
            f"=== COMPACT FAILURE TRACE ===\n{compact_log}\n\n"
            f"=== AST SLICE ({ast_inspect['file_path']} lines "
            f"{ast_inspect['start_line']}-{ast_inspect['end_line']}) ===\n"
            f"{ast_inspect['snippet']}\n\n"
            f"Output strict JSON `{{\"root_cause\": ..., \"updated_source\": ...}}`."
        )

    return [
        {
            "role": "system",
            "content": (
                "You are TracePatch CI v2. Synthesize a minimal verified fix in JSON "
                "with keys `root_cause` and `updated_source`."
            ),
        },
        {"role": "user", "content": user_prompt},
    ]


def _run_v1_pipeline(
    *,
    fixture: FixtureSpec,
    conversation_id: str,
    turn_index: int,
    followup_prompt: str | None,
    custom_ci_log: str | None,
    effective_mode: Literal["deterministic", "live"],
) -> dict[str, Any]:
    raw_log = custom_ci_log.strip() if custom_ci_log and custom_ci_log.strip() else fixture.read_ci_log()
    prior_turns = _get_cached_turns(conversation_id, "v1")

    with tool_execution_span(
        "slice_ci_log",
        {"mode": "raw", "fixture_id": fixture.id, "turn_index": turn_index},
        conversation_id=conversation_id,
    ) as sp:
        raw_log_slice = slice_ci_log(raw_log, mode="raw")
        sp.set_output(raw_log_slice)

    container_path, failing_line = extract_failure_hint(raw_log_slice, fixture.target_file)

    # Intentional v1 bug pattern: passes unnormalized container path from CI log
    try:
        with tool_execution_span(
            "inspect_repo_source",
            {
                "file_path": container_path,
                "center_line": failing_line,
                "window": 30,
                "normalize_paths": False,
            },
            conversation_id=conversation_id,
        ) as sp:
            inspect_repo_source(
                fixture.repo_dir,
                container_path,
                center_line=failing_line,
                window=30,
                normalize_paths=False,
            )
    except ToolPathResolutionError:
        pass

    # Fallback retry in v1 dumps full target source + all sibling test files
    with tool_execution_span(
        "inspect_repo_source",
        {
            "file_path": fixture.target_file,
            "normalize_paths": False,
            "fallback_retry": True,
            "include_tests": True,
        },
        conversation_id=conversation_id,
    ) as sp:
        full_inspect = inspect_repo_source(
            fixture.repo_dir,
            fixture.target_file,
            center_line=None,
            window=None,
            normalize_paths=False,
            include_tests_on_full_dump=True,
        )
        sp.set_output(full_inspect["snippet"])

    messages = _build_v1_messages(
        fixture=fixture,
        raw_log_slice=raw_log_slice,
        full_inspect=full_inspect,
        turn_index=turn_index,
        followup_prompt=followup_prompt,
        prior_turns=prior_turns,
    )

    llm_res = invoke_model_for_patch(
        fixture_id=fixture.id,
        turn_index=turn_index,
        variant="v1",
        messages=messages,
        conversation_id=conversation_id,
        effective_mode=effective_mode,
    )

    with tool_execution_span(
        "synthesize_patch_diff",
        {"target_file": fixture.target_file},
        conversation_id=conversation_id,
    ) as sp:
        diff_res = synthesize_patch_diff(
            fixture.repo_dir, fixture.target_file, llm_res["updated_source"]
        )
        sp.set_output(diff_res["patch_diff"])

    with tool_execution_span(
        "verify_patch_sandbox",
        {"target_file": fixture.target_file, "command": "pytest -q"},
        conversation_id=conversation_id,
    ) as sp:
        sandbox_res = verify_patch_sandbox(fixture.repo_dir, diff_res["patch_diff"])
        sp.set_output(sandbox_res)

    if effective_mode == "live" and not sandbox_res["passed"]:
        repair_messages = messages + [
            {
                "role": "user",
                "content": (
                    f"The previous patch failed pytest in sandbox:\n{sandbox_res['stdout']}\n"
                    f"Output corrected JSON `{{\"root_cause\": ..., \"updated_source\": ...}}`."
                ),
            }
        ]
        llm_res = invoke_model_for_patch(
            fixture_id=fixture.id,
            turn_index=turn_index,
            variant="v1",
            messages=repair_messages,
            conversation_id=conversation_id,
            effective_mode=effective_mode,
        )
        with tool_execution_span(
            "synthesize_patch_diff",
            {"target_file": fixture.target_file, "retry": True},
            conversation_id=conversation_id,
        ) as sp:
            diff_res = synthesize_patch_diff(
                fixture.repo_dir, fixture.target_file, llm_res["updated_source"]
            )
            sp.set_output(diff_res["patch_diff"])
        with tool_execution_span(
            "verify_patch_sandbox",
            {"target_file": fixture.target_file, "command": "pytest -q", "retry": True},
            conversation_id=conversation_id,
        ) as sp:
            sandbox_res = verify_patch_sandbox(fixture.repo_dir, diff_res["patch_diff"])
            sp.set_output(sandbox_res)

    _append_cached_turn(
        conversation_id,
        "v1",
        {
            "turn_index": turn_index,
            "root_cause": llm_res["root_cause"],
            "updated_source": llm_res["updated_source"],
            "patch_diff": diff_res["patch_diff"],
        },
    )

    return {
        "model_name": llm_res["model_name"],
        "root_cause": llm_res["root_cause"],
        "patch_diff": diff_res["patch_diff"],
        "sandbox_verification": sandbox_res,
    }


def _run_v2_pipeline(
    *,
    fixture: FixtureSpec,
    conversation_id: str,
    turn_index: int,
    followup_prompt: str | None,
    custom_ci_log: str | None,
    effective_mode: Literal["deterministic", "live"],
) -> dict[str, Any]:
    prior_turns = _get_cached_turns(conversation_id, "v2")
    compact_log: str | None = None
    ast_inspect: dict[str, Any] | None = None

    if turn_index >= 2 and prior_turns and not (custom_ci_log and custom_ci_log.strip()):
        # Turn 2 reuses cached Turn 1 diagnosis & patched code; only inspect normalized AST if needed
        with tool_execution_span(
            "inspect_repo_source",
            {
                "file_path": f"/github/workspace/{fixture.target_file}",
                "normalize_paths": True,
                "cache_reuse": True,
                "turn_index": turn_index,
            },
            conversation_id=conversation_id,
        ) as sp:
            ast_inspect = inspect_repo_source(
                fixture.repo_dir,
                f"/github/workspace/{fixture.target_file}",
                center_line=None,
                window=30,
                normalize_paths=True,
            )
            sp.set_output(f"AST symbol={ast_inspect.get('symbol')} lines={ast_inspect['start_line']}-{ast_inspect['end_line']}")
    else:
        raw_log = custom_ci_log.strip() if custom_ci_log and custom_ci_log.strip() else fixture.read_ci_log()
        with tool_execution_span(
            "slice_ci_log",
            {"mode": "compact", "fixture_id": fixture.id, "turn_index": turn_index},
            conversation_id=conversation_id,
        ) as sp:
            compact_log = slice_ci_log(raw_log, mode="compact")
            sp.set_output(compact_log)

        container_path, failing_line = extract_failure_hint(
            compact_log, fixture.target_file
        )
        # Inspect entire enclosing definitions if multiple functions interact
        center_hint = None if fixture.id == "py_csv_unicode_export" else failing_line
        with tool_execution_span(
            "inspect_repo_source",
            {
                "file_path": container_path,
                "center_line": center_hint,
                "window": 25,
                "normalize_paths": True,
            },
            conversation_id=conversation_id,
        ) as sp:
            ast_inspect = inspect_repo_source(
                fixture.repo_dir,
                container_path,
                center_line=center_hint,
                window=25,
                normalize_paths=True,
            )
            sp.set_output(ast_inspect["snippet"])

    messages = _build_v2_messages(
        fixture=fixture,
        compact_log=compact_log,
        ast_inspect=ast_inspect,
        turn_index=turn_index,
        followup_prompt=followup_prompt,
        prior_turns=prior_turns,
    )

    llm_res = invoke_model_for_patch(
        fixture_id=fixture.id,
        turn_index=turn_index,
        variant="v2",
        messages=messages,
        conversation_id=conversation_id,
        effective_mode=effective_mode,
    )

    with tool_execution_span(
        "synthesize_patch_diff",
        {"target_file": fixture.target_file},
        conversation_id=conversation_id,
    ) as sp:
        diff_res = synthesize_patch_diff(
            fixture.repo_dir, fixture.target_file, llm_res["updated_source"]
        )
        sp.set_output(diff_res["patch_diff"])

    with tool_execution_span(
        "verify_patch_sandbox",
        {"target_file": fixture.target_file, "command": "pytest -q"},
        conversation_id=conversation_id,
    ) as sp:
        sandbox_res = verify_patch_sandbox(fixture.repo_dir, diff_res["patch_diff"])
        sp.set_output(sandbox_res)

    if effective_mode == "live" and not sandbox_res["passed"]:
        repair_messages = messages + [
            {
                "role": "user",
                "content": (
                    f"Sandbox pytest failed:\n{sandbox_res['stdout']}\n"
                    f"Provide corrected JSON `{{\"root_cause\": ..., \"updated_source\": ...}}`."
                ),
            }
        ]
        llm_res = invoke_model_for_patch(
            fixture_id=fixture.id,
            turn_index=turn_index,
            variant="v2",
            messages=repair_messages,
            conversation_id=conversation_id,
            effective_mode=effective_mode,
        )
        with tool_execution_span(
            "synthesize_patch_diff",
            {"target_file": fixture.target_file, "retry": True},
            conversation_id=conversation_id,
        ) as sp:
            diff_res = synthesize_patch_diff(
                fixture.repo_dir, fixture.target_file, llm_res["updated_source"]
            )
            sp.set_output(diff_res["patch_diff"])
        with tool_execution_span(
            "verify_patch_sandbox",
            {"target_file": fixture.target_file, "command": "pytest -q", "retry": True},
            conversation_id=conversation_id,
        ) as sp:
            sandbox_res = verify_patch_sandbox(fixture.repo_dir, diff_res["patch_diff"])
            sp.set_output(sandbox_res)

    _append_cached_turn(
        conversation_id,
        "v2",
        {
            "turn_index": turn_index,
            "root_cause": llm_res["root_cause"],
            "updated_source": llm_res["updated_source"],
            "patch_diff": diff_res["patch_diff"],
        },
    )

    return {
        "model_name": llm_res["model_name"],
        "root_cause": llm_res["root_cause"],
        "patch_diff": diff_res["patch_diff"],
        "sandbox_verification": sandbox_res,
    }


def run_agent(
    *,
    fixture_id: str,
    variant: Literal["v1", "v2"] = "v2",
    conversation_id: str | None = None,
    turn_index: int = 1,
    followup_prompt: str | None = None,
    custom_ci_log: str | None = None,
    mode: Literal["auto", "deterministic", "live"] = "auto",
) -> RunResult:
    """Execute one TracePatch CI diagnosis & patch run instrumented with Sentry 3.1.0."""
    fixture = get_fixture(fixture_id)
    conv_id = conversation_id or f"conv-{uuid.uuid4().hex[:12]}"
    run_id = f"run-{variant}-{uuid.uuid4().hex[:10]}"
    effective_turn = (
        2 if (turn_index == 1 and followup_prompt and followup_prompt.strip()) else turn_index
    )
    release = (
        "tracepatch-ci@v1-baseline"
        if variant == "v1"
        else "tracepatch-ci@v2-remediated"
    )
    effective_mode = resolve_effective_mode(mode)
    agent_name = f"tracepatch-ci-{variant}"

    with sentry_run_context(release=release, conversation_id=conv_id) as recorder:
        with agent_invocation_span(
            agent_name=agent_name,
            variant=variant,
            conversation_id=conv_id,
            available_tools=AVAILABLE_TOOLS,
            turn_index=effective_turn,
        ):
            if variant == "v1":
                outcome = _run_v1_pipeline(
                    fixture=fixture,
                    conversation_id=conv_id,
                    turn_index=effective_turn,
                    followup_prompt=followup_prompt,
                    custom_ci_log=custom_ci_log,
                    effective_mode=effective_mode,
                )
            else:
                outcome = _run_v2_pipeline(
                    fixture=fixture,
                    conversation_id=conv_id,
                    turn_index=effective_turn,
                    followup_prompt=followup_prompt,
                    custom_ci_log=custom_ci_log,
                    effective_mode=effective_mode,
                )

    spans = [SpanRecord(**s) for s in recorder.spans]
    errors = [CapturedError(**e) for e in recorder.captured_errors]

    chat_spans = [s for s in spans if s.op == "gen_ai.chat"]
    tool_spans = [s for s in spans if s.op == "gen_ai.execute_tool"]
    root_spans = [s for s in spans if s.op == "gen_ai.invoke_agent" or s.is_segment]

    input_tokens = sum(
        int(s.attributes.get("gen_ai.usage.input_tokens") or 0) for s in chat_spans
    )
    output_tokens = sum(
        int(s.attributes.get("gen_ai.usage.output_tokens") or 0) for s in chat_spans
    )
    total_tokens = sum(
        int(s.attributes.get("gen_ai.usage.total_tokens") or 0) for s in chat_spans
    )
    broken_tool_calls = sum(1 for s in tool_spans if s.status != "ok")
    duration_ms = (
        root_spans[0].duration_ms
        if root_spans
        else round(sum(s.duration_ms for s in spans), 3)
    )

    metrics = RunMetrics(
        duration_ms=duration_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        estimated_cost_usd=estimate_cost_usd(input_tokens, output_tokens),
        llm_calls=len(chat_spans),
        tool_calls=len(tool_spans),
        broken_tool_calls=broken_tool_calls,
        span_count=len(spans),
    )

    return RunResult(
        run_id=run_id,
        variant=variant,
        release=release,
        fixture_id=fixture.id,
        conversation_id=conv_id,
        turn_index=effective_turn,
        llm_mode=effective_mode,
        model_name=outcome["model_name"] or get_configured_model_name(),
        sentry_cloud_forwarded=recorder.sentry_cloud_forwarded,
        trace_id=recorder.trace_id,
        root_cause=outcome["root_cause"],
        patch_diff=outcome["patch_diff"],
        sandbox_verification=SandboxVerification(**outcome["sandbox_verification"]),
        metrics=metrics,
        spans=spans,
        captured_errors=errors,
    )


def compare_variants(
    *,
    fixture_id: str,
    conversation_id: str | None = None,
    turn_index: int = 1,
    followup_prompt: str | None = None,
    custom_ci_log: str | None = None,
    mode: Literal["auto", "deterministic", "live"] = "auto",
) -> CompareResponse:
    """Run both v1 (baseline) and v2 (remediated) under a shared conversation_id and compute deltas."""
    conv_id = conversation_id or f"conv-{uuid.uuid4().hex[:12]}"
    v1_res = run_agent(
        fixture_id=fixture_id,
        variant="v1",
        conversation_id=conv_id,
        turn_index=turn_index,
        followup_prompt=followup_prompt,
        custom_ci_log=custom_ci_log,
        mode=mode,
    )
    v2_res = run_agent(
        fixture_id=fixture_id,
        variant="v2",
        conversation_id=conv_id,
        turn_index=turn_index,
        followup_prompt=followup_prompt,
        custom_ci_log=custom_ci_log,
        mode=mode,
    )

    v1_in = v1_res.metrics.input_tokens
    v2_in = v2_res.metrics.input_tokens
    input_reduction = (
        round(((v1_in - v2_in) / v1_in) * 100.0, 2) if v1_in > 0 else 0.0
    )

    v1_tot = v1_res.metrics.total_tokens
    v2_tot = v2_res.metrics.total_tokens
    total_reduction = (
        round(((v1_tot - v2_tot) / v1_tot) * 100.0, 2) if v1_tot > 0 else 0.0
    )

    v1_cost = v1_res.metrics.estimated_cost_usd
    v2_cost = v2_res.metrics.estimated_cost_usd
    cost_reduction = (
        round(((v1_cost - v2_cost) / v1_cost) * 100.0, 2) if v1_cost > 0 else 0.0
    )

    comparison = ComparisonSummary(
        input_token_reduction_pct=input_reduction,
        total_token_reduction_pct=total_reduction,
        broken_tools_eliminated=v1_res.metrics.broken_tool_calls
        - v2_res.metrics.broken_tool_calls,
        latency_delta_ms=round(
            v2_res.metrics.duration_ms - v1_res.metrics.duration_ms, 3
        ),
        cost_reduction_pct=cost_reduction,
        both_verified_in_sandbox=bool(
            v1_res.sandbox_verification.passed and v2_res.sandbox_verification.passed
        ),
    )

    return CompareResponse(
        fixture_id=fixture_id,
        conversation_id=conv_id,
        v1=v1_res,
        v2=v2_res,
        comparison=comparison,
    )
