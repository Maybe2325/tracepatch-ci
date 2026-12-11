# Live Sentry Cloud Trace Ingestion, Screenshot Checklist & 90s Video Storyboard

This guide walks through the exact 5-minute workflow for generating **authentic live Sentry Cloud traces** with your own `SENTRY_DSN` and an open-weight LLM provider (accessible directly from Mainland China or globally), capturing the 4 high-impact Sentry screenshots required by the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02), and optionally recording a crisp 90-second walkthrough video.

---

## Part 1 — Send Live Traces to Your Sentry Project (3 Minutes)

### Step 1: Create a Sentry Python Project & Copy `SENTRY_DSN`
1. Sign in to [sentry.io](https://sentry.io) (Free Developer tier works out of the box — no paid plan required).
2. Go to **Projects → Create Project**, choose **Python**, and name it `tracepatch-ci`.
3. Copy the **DSN** URL (`https://<public_key>@o<org>.ingest.us.sentry.io/<project_id>`).

### Step 2: Configure `.env` with `SENTRY_DSN` + Open-Weight Model Key
Copy `.env.example` to `.env` (already git-ignored so your keys stay private):

```bash
cp .env.example .env
```

Fill in `.env` using **any** OpenAI-compatible open-weight model endpoint:

- **Option A — DeepSeek (Open-Weight DeepSeek-V3, direct access in Mainland China)**:
  ```ini
  SENTRY_DSN=https://YOUR_KEY@oYOUR_ORG.ingest.us.sentry.io/YOUR_PROJECT
  OPENAI_BASE_URL=https://api.deepseek.com/v1
  OPENAI_API_KEY=sk-your-deepseek-key
  OPENAI_MODEL=deepseek-chat
  TRACEPATCH_MODE=live
  ```
- **Option B — Alibaba Cloud Bailian / DashScope (Open-Weight `qwen2.5-coder-32b-instruct`)**:
  ```ini
  SENTRY_DSN=https://YOUR_KEY@oYOUR_ORG.ingest.us.sentry.io/YOUR_PROJECT
  OPENAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
  OPENAI_API_KEY=sk-your-dashscope-key
  OPENAI_MODEL=qwen2.5-coder-32b-instruct
  TRACEPATCH_MODE=live
  ```
- **Option C — Local Ollama (100% free local open-weight execution)**:
  ```ini
  SENTRY_DSN=https://YOUR_KEY@oYOUR_ORG.ingest.us.sentry.io/YOUR_PROJECT
  OPENAI_BASE_URL=http://127.0.0.1:11434/v1
  OPENAI_API_KEY=ollama
  OPENAI_MODEL=qwen2.5-coder:14b
  TRACEPATCH_MODE=live
  ```

### Step 3: Run the One-Command Live Trace Suite
```bash
.venv/bin/python scripts/run_live_traces.py \
  --mode live \
  --markdown-report artifacts/live_sentry_metrics.md
```

This single command:
1. Executes **`v1-baseline`** (`release=tracepatch-ci@v1-baseline`) and **`v2-remediated`** (`release=tracepatch-ci@v2-remediated`) across all 4 CI failure fixtures;
2. Executes **Turn 1 + Turn 2 multi-turn follow-ups** grouped under shared `gen_ai.conversation.id` identifiers;
3. Flushes all `gen_ai.invoke_agent`, `gen_ai.chat`, `gen_ai.execute_tool` spans and `v1` `ToolPathResolutionError` exception events directly to your Sentry Cloud project;
4. Writes the exact live measured latency, input/output token counts, error counts, and Sentry `trace_id`s to `artifacts/live_sentry_metrics.md` ready to paste into `docs/DEV_SUBMISSION_POST.md`!

---

## Part 2 — The 4 High-Impact Sentry Cloud Screenshots to Capture

Wait ~15–30 seconds after `run_live_traces.py` completes, then open your Sentry dashboard and capture these 4 screenshots (crop out any private browser bookmarks/tabs):

### Screenshot 1: AI Agents Overview (`Explore → Agents` or `Dashboards → AI Agents`)
- **What to show**: The top-level `TracePatchCI` agent overview card showing total agent runs, token consumption distribution, average duration, and tool error rate across releases.
- **Why judges care**: Immediately proves authentic `sentry-sdk` 3.x AI Agent Monitoring ingestion rather than generic web transaction tracing.

### Screenshot 2: `v1-baseline` Span Waterfall (`Bonus: Broken Tool Calls` + `Spotting Wasted Tokens`)
- **How to find it**: Filter by `release:tracepatch-ci@v1-baseline` and click any `invoke_agent TracePatchCI` trace.
- **What to show**:
  1. The red `gen_ai.execute_tool` (`execute_tool inspect_repo_source`) error span where `/github/workspace/src/...` triggered `ToolPathResolutionError` (linked to a Sentry Issue!);
  2. The oversized `gen_ai.chat` span showing inflated `gen_ai.usage.input_tokens` (~8,500–11,000+ input tokens per call) from forwarding unstripped 30KB+ raw CI logs and blind retry context.

### Screenshot 3: `v2-remediated` Span Waterfall (Clean Single-Pass Execution)
- **How to find it**: Filter by `release:tracepatch-ci@v2-remediated` on the same fixture.
- **What to show**:
  1. Compact `execute_tool slice_ci_log` -> `chat <model>` -> `execute_tool inspect_repo_source` -> `chat <model>` -> `execute_tool synthesize_patch_diff` -> `execute_tool verify_patch_sandbox` waterfall with **0 red error spans**;
  2. Dramatically smaller `gen_ai.usage.input_tokens` (~75%–85% reduction) and verified `[REDACTED]` PII scrubbing on `gen_ai.tool.output`!

### Screenshot 4: Multi-Turn `Conversations` View (`Bonus: Conversations`)
- **How to find it**: Navigate to **`Explore → Agents → Conversations`** (or filter spans by `gen_ai.conversation.id`).
- **What to show**: A single conversation session grouping **Turn 1** (initial CI failure fix) and **Turn 2** (*"Keep backward compatibility..."* follow-up constraint), showing aggregated multi-turn tokens and latency.

### Screenshot 5 (Optional Bonus): TracePatch CI Web Workbench Side-by-Side View
- Open `http://127.0.0.1:8080` (via `.venv/bin/uvicorn tracepatch.server:app --port 8080`) or your public GitHub Pages / Cloudflare Pages URL, run **`Run A/B Trace Comparison (v1 vs v2)`**, and screenshot the dual waterfall + green `pytest` sandbox verification diff!

---

## Part 3 — Optional 90-Second Demo Video Storyboard

A crisp 90-second screen recording (no facecam required; English captions or voiceover) elevates `Practical Value` and `Write-Up Clarity`:

| Timestamp | Visual On Screen | Narration / Caption Key Point |
| --- | --- | --- |
| `0:00 – 0:15` | **TracePatch CI Web Workbench** showing a 33KB noisy GitHub Actions failure log (`py_pagination_offbyone`) | *"CI logs bury single-line bugs inside megabytes of noisy output. I built TracePatch CI—an agent that diagnoses failing builds, synthesizes minimal diffs, and verifies them in an isolated pytest sandbox."* |
| `0:15 – 0:38` | Click **Run A/B Trace Comparison** -> Zoom into **Sentry Cloud `v1-baseline` Trace Waterfall** | *"When I instrumented v1 with Sentry Agent Tracing (`sentry-sdk` 3.1), the waterfall exposed two hidden killers: unnormalized `/github/workspace` paths broke `inspect_repo_source` triggering blind LLM retries, and raw logs wasted over 80% of input tokens."* |
| `0:38 – 0:60` | Switch to **Sentry Cloud `v2-remediated` Trace Waterfall** + click a `gen_ai.execute_tool` span showing `[REDACTED]` secrets | *"Guided by Sentry spans, v2 adds ANSI/log slicing, workspace path normalization, AST symbol windowing, and automatic PII redaction—eliminating tool crashes and cutting input tokens by ~80% while passing sandbox pytest."* |
| `0:60 – 0:90` | Type Turn 2 follow-up in Workbench -> Switch to **Sentry `Conversations` View** (`gen_ai.conversation.id`) | *"Using `sentry_sdk.ai.set_conversation_id`, multi-turn developer follow-ups group cleanly under Sentry Conversations, where v2 reuses structured triage context instead of re-reading 30KB logs."* |
