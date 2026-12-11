# TracePatch CI — Technical Architecture & Sentry Agent Tracing Specification

## 1. System Overview

**TracePatch CI** is an observability-driven software engineering agent that transforms noisy CI build logs into **sandbox-verified minimal Unified Diffs**. Rather than wrapping a single prompt around a chat endpoint, TracePatch CI executes a deterministic 4-tool diagnostic and verification loop instrumented end-to-end with **`sentry-sdk==3.1.0`** v2 streamed spans.

To demonstrate how **Sentry AI Agent Monitoring** uncovers real production agent pathologies—and quantifies the engineering fix—TracePatch CI ships both pipelines side-by-side under distinct Sentry `release` tags:

- `tracepatch-ci@v1-baseline`: Naive agent pipeline exhibiting raw CI log prompt stuffing, unnormalized container path tool crashes, blind LLM retry loops, and stateless multi-turn re-scanning.
- `tracepatch-ci@v2-remediated`: Sentry-guided remediation featuring log digest slicing, workspace path normalization, AST-bounded source windowing, and stateful multi-turn context reuse.

---

## 2. Native `sentry-sdk==3.1.0` v2 Streamed Span Hierarchy

`sentry-sdk` 3.x introduced major architectural changes over 2.x: all spans stream natively (`sentry.trace_lifecycle = "stream"`), `send_default_pii` is replaced by granular `data_collection={"gen_ai": {"inputs": True, "outputs": True}}`, and `sentry_sdk.start_span(name=..., attributes=...)` uses OpenTelemetry-aligned typed attributes (`"sentry.op"`).

Every TracePatch CI turn emits the following span tree:

```text
[gen_ai.invoke_agent] invoke_agent TracePatchCI
  │  attributes:
  │    sentry.op = "gen_ai.invoke_agent"
  │    gen_ai.operation.name = "invoke_agent"
  │    gen_ai.agent.name = "TracePatchCI"
  │    gen_ai.conversation.id = "<session-uuid>"
  │    gen_ai.request.available_tools = '["slice_ci_log","inspect_repo_source","synthesize_patch_diff","verify_patch_sandbox"]'
  │    agent.variant = "v1" | "v2"
  │    agent.turn_index = 1 | 2
  │
  ├── [gen_ai.execute_tool] execute_tool slice_ci_log
  │     gen_ai.tool.name = "slice_ci_log"
  │     gen_ai.tool.input / gen_ai.tool.output (PII-scrubbed JSON)
  │
  ├── [gen_ai.chat] chat <open-weight-model>   (Diagnosis & File Target Selection)
  │     gen_ai.request.model, gen_ai.request.messages
  │     gen_ai.response.text
  │     gen_ai.usage.input_tokens, gen_ai.usage.output_tokens, gen_ai.usage.total_tokens
  │
  ├── [gen_ai.execute_tool] execute_tool inspect_repo_source
  │     * In v1: crashes with ToolPathResolutionError on `/github/workspace/...`
  │       -> span.status = "error" + sentry_sdk.capture_exception()
  │       -> triggers extra retry [gen_ai.chat] + fallback full-repo dump!
  │     * In v2: strips container prefix & extracts enclosing Python AST symbol block cleanly.
  │
  ├── [gen_ai.chat] chat <open-weight-model>   (Minimal Patch Synthesis)
  │
  ├── [gen_ai.execute_tool] execute_tool synthesize_patch_diff
  │     Computes standard Unified Diff (`difflib.unified_diff`) against target file.
  │
  └── [gen_ai.execute_tool] execute_tool verify_patch_sandbox
        Copies mini-repo into isolated TemporaryDirectory, confirms pre-patch failure,
        applies Unified Diff, and runs real `pytest -q` subprocess verification.
```

---

## 3. Tee Transport & Dual Execution Modes

### 3.1 `TeeRecordingTransport`
To allow **both** live Sentry Cloud ingestion and real-time waterfall inspection inside the TracePatch CI Web Workbench (and `pytest` assertions):

- When `SENTRY_DSN` is configured, `TeeRecordingTransport` records every outgoing v2 `span` and `event` envelope item in thread-safe local memory **and** forwards the untouched envelope to Sentry's real `HttpTransport`.
- When `SENTRY_DSN` is omitted (e.g., offline testing or zero-secret CI checks), `sentry_sdk` still runs its full tracing pipeline against an inert local transport—meaning every span ID, parent-child segment link, timestamp, and attribute displayed in the UI comes from genuine `sentry-sdk==3.1.0` execution.

### 3.2 Live Open-Weight LLM vs. Deterministic Benchmark Replay
- **Live Open-Weight LLM Mode (`OPENAI_API_KEY` configured)**: Uses the official `openai` Python SDK against any OpenAI-compatible open-weight provider (**DeepSeek-V3**, **Qwen2.5-Coder via DashScope/SiliconFlow**, or local **Ollama**), automatically traced by `sentry_sdk.integrations.openai.OpenAIIntegration`.
- **Deterministic Sandbox Mode (No API key required)**: Executes the exact same 4 tools, prompt construction, PII scrubbing, unified diff synthesis, and real subprocess `pytest` sandbox verification while computing token usage deterministically over the real constructed prompts so judges can reproduce the `v1` vs `v2` structural delta without needing or exposing paid API credentials.

---

## 4. Security & Privacy Hygiene

1. **Pre-Span Secret & PII Redaction**: CI failure logs routinely leak bearer tokens, DSNs, or developer email addresses. Before any string is attached to `gen_ai.tool.input`, `gen_ai.tool.output`, or `gen_ai.request.messages`, `scrub_sensitive_text()` redacts:
   - `Bearer <token>` / `sk-...` / `ghp_...` API secrets
   - `https://<key>@...ingest.sentry.io/...` DSN credentials
   - Email addresses (`user@domain.tld`)
2. **Isolated Subprocess Verification**: `verify_patch_sandbox` operates exclusively inside an ephemeral `tempfile.TemporaryDirectory()` copy with a hard subprocess timeout (`15s`), never mutating benchmark fixture source trees.
3. **Public Demo Rate Limiting**: `server.py` enforces per-IP sliding-window rate limits on `/api/run` and `/api/compare` and supports an optional `JUDGE_PASSCODE` header gate when live cloud LLM keys are mounted.
