# TracePatch CI

**Observability-Driven CI Build-Failure Diagnosis & Sandbox-Verified Patch Synthesis Agent — Instrumented End-to-End with [Sentry Agent Tracing](https://docs.sentry.io/platforms/python/tracing/instrumentation/custom-instrumentation/ai-agents-module/) (`sentry-sdk` 3.1.0)**

[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](./pyproject.toml)
[![Sentry SDK 3.1.0](https://img.shields.io/badge/sentry--sdk-3.1.0-362D59.svg)](https://pypi.org/project/sentry-sdk/)

> Built for the **[Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)** (`#sentrychallenge`) · [简体中文文档 (README_ZH.md)](./README_ZH.md) · [Technical Architecture](./docs/ARCHITECTURE.md) · [AI Usage Disclosure](./docs/AI_DISCLOSURE.md)

---

## Why TracePatch CI?

When a CI pipeline fails, the actual root cause is often a 3-line bug buried under **30 KB+ of pip/npm installation chatter, ANSI color escape codes, and container-prefixed stack traces** (`/github/workspace/src/...`).

Naive coding agents appear to "work" when tested on toy prompts, yet quietly suffer from three severe production pathologies that only become visible under span-level agent tracing:
1. **Massive Token Waste**: Dumping raw 32 KB CI logs and full repository files into every LLM turn (`~9,000+` input tokens per call).
2. **Silent Broken Tool Loops**: Passing container paths (`/github/workspace/...`) directly to local repo readers, crashing tool calls (`ToolPathResolutionError`) and triggering wasteful fallback retries.
3. **Stateless Multi-Turn Re-Scanning**: Re-ingesting the entire raw CI log on follow-up constraints (*"Keep backward compatibility—don't change the public signature"*).

**TracePatch CI** solves the real developer workflow—diagnosing noisy CI failures, synthesizing minimal **Unified Diff** patches, and verifying them inside an **isolated `pytest` subprocess sandbox**—while running **`v1-baseline`** and **`v2-remediated`** side-by-side so you can inspect the exact Sentry `gen_ai.*` span waterfall before and after optimization.

---

## Architecture & Native `sentry-sdk` 3.1.0 Span Hierarchy

```mermaid
flowchart TD
    IN["Noisy 32KB CI Log + Failing Repo + Multi-Turn Follow-up"] --> ORCH["TracePatch Orchestrator (FastAPI / CLI / Static Replay)"]
    ORCH --> SENTRY["Sentry SDK 3.1.0 Context (set_conversation_id + Release v1/v2 + PII Scrubber)"]
    SENTRY --> ROOT["gen_ai.invoke_agent: invoke_agent TracePatchCI"]
    ROOT --> T1["gen_ai.execute_tool: slice_ci_log"]
    ROOT --> T2["gen_ai.execute_tool: inspect_repo_source"]
    ROOT --> CHAT["gen_ai.chat: Open-Weight Model (OpenAIIntegration)"]
    ROOT --> T3["gen_ai.execute_tool: synthesize_patch_diff"]
    ROOT --> T4["gen_ai.execute_tool: verify_patch_sandbox (Isolated pytest)"]
    T4 --> OUT["Verified Unified Diff + Sentry Cloud Traces + Dual Waterfall Workbench"]
```

### Key Observability & Engineering Highlights
- **Native `sentry-sdk==3.1.0` v2 Streamed Spans**: Uses 3.x `data_collection={"gen_ai": {"inputs": True, "outputs": True}}`, `OpenAIIntegration()`, `sentry_sdk.ai.set_conversation_id()`, and typed `gen_ai.*` attributes (`gen_ai.invoke_agent`, `gen_ai.chat`, `gen_ai.execute_tool`).
- **Pre-Span Secret & PII Redaction**: Automatically scrubs `Bearer` tokens, `sk-...` / `ghp_...` keys, Sentry DSNs, and developer emails into `[REDACTED]` (and tags spans with `tracepatch.pii_scrubbed_count`) before spans leave the process.
- **Tee Recording Transport**: Simultaneously streams real envelopes to **Sentry Cloud** (when `SENTRY_DSN` is set) and captures normalized v2 span trees in memory for the built-in **Interactive Dual Waterfall Workbench** and `pytest` assertions.
- **Open-Weight Model Native**: Works seamlessly with any OpenAI-compatible open-weight provider (**DeepSeek-V3**, **Qwen2.5-Coder** via Alibaba DashScope or SiliconFlow, or local **Ollama**), plus a zero-key **Deterministic Benchmark Replay Mode** so judges can run every fixture and sandbox test out of the box.

---

## Measured `v1-baseline` vs. `v2-remediated` Results

> **Transparency Note**: The table below comes directly from running `python scripts/run_live_traces.py --mode deterministic` against all 4 runnable failure mini-repositories (`benchmarks/fixtures/*`), capturing real `sentry-sdk==3.1.0` v2 span envelopes and executing real isolated `pytest` sandbox verification (`docs/LOCAL_BENCHMARK_REPORT.md`). To reproduce with live open-weight LLM inference and push traces to your own Sentry Cloud dashboard, run `--mode live` (see [Live Sentry Cloud Setup](#live-sentry-cloud--open-weight-llm-setup)).

| Fixture | Turn | `v1` Input Tokens | `v2` Input Tokens | Input Token Reduction | `v1 -> v2` Broken Tools | `v1` Cost (Est.) | `v2` Cost (Est.) | Isolated `pytest` Sandbox |
| --- | --- | ---: | ---: | ---: | :---: | ---: | ---: | :---: |
| `py_pagination_offbyone` | Turn 1 | 8,816 | 793 | **-91.0%** | `1 -> 0` | `$0.002717` | `$0.000525` | **PASS** |
| `py_pagination_offbyone` | Turn 2 (Follow-up) | 9,166 | 397 | **-95.7%** | `1 -> 0` | `$0.002851` | `$0.000458` | **PASS** |
| `py_config_schema_drift` | Turn 1 | 8,721 | 885 | **-89.8%** | `1 -> 0` | `$0.002865` | `$0.000724` | **PASS** |
| `py_config_schema_drift` | Turn 2 (Follow-up) | 9,213 | 541 | **-94.1%** | `1 -> 0` | `$0.003009` | `$0.000642` | **PASS** |
| `py_retry_timeout_leak` | Turn 1 | 9,318 | 1,090 | **-88.3%** | `1 -> 0` | `$0.003047` | `$0.000800` | **PASS** |
| `py_retry_timeout_leak` | Turn 2 (Follow-up) | 9,827 | 557 | **-94.3%** | `1 -> 0` | `$0.003193` | `$0.000665` | **PASS** |
| `py_csv_unicode_export` | Turn 1 | 8,726 | 863 | **-90.1%** | `1 -> 0` | `$0.002956` | `$0.000807` | **PASS** |
| `py_csv_unicode_export` | Turn 2 (Follow-up) | 9,293 | 616 | **-93.4%** | `1 -> 0` | `$0.003177` | `$0.000809` | **PASS** |

---

## Quick Start (Zero API Keys Required)

```bash
git clone https://github.com/Maybe2325/tracepatch-ci.git
cd tracepatch-ci

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .

# 1. Run the automated verification suite (Sentry 3.1.0 spans, PII scrubbing & sandbox diffs)
pytest -v

# 2. Launch the full-stack FastAPI engine + Interactive Observability Workbench
uvicorn tracepatch.server:app --host 127.0.0.1 --port 8080
```

Open `http://127.0.0.1:8080` in your browser to run live A/B trace comparisons, inspect `gen_ai.*` span attributes and `[REDACTED]` PII markers, test multi-turn follow-ups under a shared `gen_ai.conversation.id`, and inspect verified Unified Diffs.

> **Zero-Backend Static Hosting**: The `web/` folder is pure HTML5 + Vanilla CSS + ES Modules with zero build steps. When deployed to **GitHub Pages** or **Cloudflare Pages**, it automatically detects static mode and replays genuine `sentry-sdk` 3.1.0 captured envelopes from `web/fallback_runs.json`.

---

## Live Sentry Cloud + Open-Weight LLM Setup

1. Copy `.env.example` to `.env` (git-ignored) and add your Python project's `SENTRY_DSN` plus any OpenAI-compatible open-weight model endpoint (e.g., **DeepSeek**, **Alibaba Cloud DashScope Qwen2.5-Coder**, **SiliconFlow**, or local **Ollama**):

```bash
cp .env.example .env
```

2. Run the live trace ingestion & benchmark generator:

```bash
python scripts/run_live_traces.py \
  --mode live \
  --markdown-report artifacts/live_sentry_metrics.md
```

3. Open your Sentry dashboard under **`Explore → Agents`** (or **`Dashboards → AI Agents`**) and **`Conversations`** to inspect `tracepatch-ci@v1-baseline` vs. `tracepatch-ci@v2-remediated` waterfalls! See [docs/SENTRY_SCREENSHOT_GUIDE.md](./docs/SENTRY_SCREENSHOT_GUIDE.md) for the complete walkthrough.

---

## Repository Structure

```text
tracepatch-ci/
├── LICENSE                          # MIT Open-Source License
├── pyproject.toml                   # Package metadata & pytest config
├── requirements.txt                 # Pinned runtime & test dependencies
├── .env.example                     # Safe environment variable template
├── src/tracepatch/
│   ├── tracing.py                   # sentry-sdk 3.1.0 client, gen_ai.* spans, PII scrubber, Tee transport
│   ├── tools.py                     # slice_ci_log, inspect_repo_source, synthesize_patch_diff, verify_patch_sandbox
│   ├── llm.py                       # OpenAI-compatible open-weight LLM adapter + deterministic replay
│   ├── agent.py                     # v1-baseline & v2-remediated pipelines + multi-turn conversation state
│   ├── fixtures.py                  # Benchmark fixture loader & scrubbed log previews
│   └── server.py                    # FastAPI API + rate limiter + static workbench mount
├── benchmarks/fixtures/             # 4 real runnable failing Python mini-repos + ~32KB noisy CI logs
├── scripts/run_live_traces.py       # Batch Sentry trace runner, JSON fallback exporter & Markdown reporter
├── web/                             # Zero-dependency HTML5 + Vanilla CSS + ES Module workbench (EN / 中文)
├── tests/                           # 11 pytest integration tests for Sentry spans, PII scrubbing & sandbox diffs
└── docs/                            # Architecture spec, Sentry screenshot guide, DEV post draft & AI disclosure
```

---

## License & AI Disclosure

- Released under the **[MIT License](./LICENSE)**.
- Built with transparent human-directed AI agent assistance — see **[docs/AI_DISCLOSURE.md](./docs/AI_DISCLOSURE.md)** for full details.
