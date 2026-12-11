# AI Usage & Authorship Disclosure

> **Competition**: [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02) (DEV × Sentry, December 2026)
> **Project**: **TracePatch CI** (`Maybe2325/tracepatch-ci`)
> **License**: MIT

---

## 1. Human Participant Responsibility & Direction

This submission was initiated, directed, reviewed, and submitted by a solo human developer (**Maybe2325**). Specifically, the human participant is responsible for:

- Selecting the competition track, verifying contest eligibility and rules, and approving the **TracePatch CI** product concept and dual-pipeline (`v1-baseline` vs. `v2-remediated`) architecture;
- Registering and managing personal accounts (`dev.to`, `sentry.io`, GitHub, and open-weight LLM API providers);
- Provisioning live credentials (`SENTRY_DSN` and open-weight model API keys locally via untracked `.env`), executing live trace ingestion against Sentry Cloud, capturing authentic Sentry dashboard screenshots, and reviewing all metrics and code prior to final publication.

## 2. Scope of AI-Assisted Development (Vibe Coding / Agentic Engineering)

In accordance with the [DEV Official Hackathon Rules](https://dev.to/page/official-hackathon-rules) and community transparency best practices, AI coding agents (**Google Antigravity** with Pro-tier subagents) were extensively used during the December 9–27, 2026 contest window for:

- **Research & SDK Verification**: Inspecting `sentry-sdk==3.1.0` v3 breaking changes (`sentry_sdk.start_span` v2 streamed attributes, `data_collection={"gen_ai": ...}`, `OpenAIIntegration`, and `sentry_sdk.ai.set_conversation_id`);
- **Code Implementation**: Generating the Python multi-step CI diagnosis & patch agent (`src/tracepatch/`), the 4 runnable mini-repository CI failure benchmark fixtures (`benchmarks/fixtures/`), the `pytest` verification suite (`tests/`), and the zero-framework HTML/CSS/ES-Module observability workbench (`web/`);
- **Documentation & Submission Drafting**: Drafting architecture documentation, screenshot & video walkthrough scripts, and the English DEV submission write-up structure.

## 3. Integrity & Anti-Fabrication Commitments

1. **Original Contest-Window Work**: All code, benchmark fixtures, UI components, and documentation in `tracepatch-ci` were created from scratch during the official contest period (after December 9, 2026).
2. **Real Execution & No Fabricated Metrics**:
   - Every local benchmark metric reported in this repository is produced by genuinely executing the Python agent, capturing real `sentry-sdk==3.1.0` v2 streamed span envelopes, and running isolated `pytest` sandbox verification onUnified Diff patches.
   - Local deterministic benchmark measurements (`TRACEPATCH_MODE=deterministic`) and live open-weight LLM + Sentry Cloud runs (`TRACEPATCH_MODE=live`) are explicitly labeled and never conflated.
3. **Zero Secret / PII Exposure**: No live API keys, `SENTRY_DSN` endpoints, or personal credentials are committed to version control, and runtime span payloads pass through `scrub_sensitive_text()` prior to span attribute assignment.
