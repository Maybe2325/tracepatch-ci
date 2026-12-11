#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import sentry_sdk

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tracepatch.agent import clear_conversation_memory, compare_variants  # noqa: E402
from tracepatch.fixtures import list_fixtures  # noqa: E402
from tracepatch.llm import get_configured_model_name, resolve_effective_mode  # noqa: E402


def run_benchmark_suite(
    requested_mode: Literal["auto", "deterministic", "live"],
) -> dict[str, Any]:
    clear_conversation_memory()
    effective_mode = resolve_effective_mode(requested_mode)
    model_name = get_configured_model_name()
    sentry_cloud_configured = bool(os.environ.get("SENTRY_DSN", "").strip())

    fixtures = list_fixtures()
    public_fixtures = [f.to_public_dict() for f in fixtures]
    comparisons: dict[str, dict[str, Any]] = {}
    any_cloud_forwarded = False

    for spec in fixtures:
        conv_id = f"conv-{spec.id}-{uuid.uuid4().hex[:8]}"
        turn1 = compare_variants(
            fixture_id=spec.id,
            conversation_id=conv_id,
            turn_index=1,
            followup_prompt=None,
            mode=effective_mode,
        )
        turn2 = compare_variants(
            fixture_id=spec.id,
            conversation_id=conv_id,
            turn_index=2,
            followup_prompt=spec.suggested_followup,
            mode=effective_mode,
        )
        if (
            turn1.v1.sentry_cloud_forwarded
            or turn1.v2.sentry_cloud_forwarded
            or turn2.v1.sentry_cloud_forwarded
            or turn2.v2.sentry_cloud_forwarded
        ):
            any_cloud_forwarded = True

        comparisons[spec.id] = {
            "turn_1": turn1.model_dump(mode="json"),
            "turn_2": turn2.model_dump(mode="json"),
        }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sentry_sdk_version": sentry_sdk.VERSION,
        "mode": effective_mode,
        "model_name": model_name,
        "sentry_cloud_configured": sentry_cloud_configured,
        "sentry_cloud_forwarded": any_cloud_forwarded,
        "fixtures": public_fixtures,
        "comparisons": comparisons,
    }


def render_markdown_report(bundle: dict[str, Any]) -> str:
    mode_label = (
        "Live Open-Weight LLM Mode"
        if bundle["mode"] == "live"
        else "Deterministic Local Benchmark Mode"
    )
    sentry_label = (
        "Sentry Cloud (`SENTRY_DSN` configured & forwarded)"
        if bundle["sentry_cloud_forwarded"]
        else "Offline Local `TeeRecordingTransport` (no `SENTRY_DSN` configured)"
    )

    lines = [
        "# TracePatch CI — Measured A/B Benchmark Report",
        "",
        f"- **Execution Mode**: `{bundle['mode']}` ({mode_label})",
        f"- **Model**: `{bundle['model_name']}`",
        f"- **Sentry Transport**: {sentry_label}",
        f"- **Generated At**: `{bundle['generated_at']}`",
        "",
        "| Fixture | Turn | v1 In Tok | v2 In Tok | Input Red. | v1 Broken | v2 Broken | v1 Latency (ms) | v2 Latency (ms) | v1 Cost (USD) | v2 Cost (USD) | Sandbox Pass | v1 Trace ID | v2 Trace ID |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|:---:|---|---|",
    ]

    for fixture in bundle["fixtures"]:
        fid = fixture["id"]
        for turn_key, turn_label in (("turn_1", "Turn 1"), ("turn_2", "Turn 2")):
            comp = bundle["comparisons"][fid][turn_key]
            v1 = comp["v1"]
            v2 = comp["v2"]
            c = comp["comparison"]
            v1_m = v1["metrics"]
            v2_m = v2["metrics"]
            pass_str = "PASS" if c["both_verified_in_sandbox"] else "FAIL"
            lines.append(
                f"| `{fid}` | {turn_label} | {v1_m['input_tokens']} | {v2_m['input_tokens']} | "
                f"{c['input_token_reduction_pct']:.1f}% | {v1_m['broken_tool_calls']} | "
                f"{v2_m['broken_tool_calls']} | {v1_m['duration_ms']:.1f} | "
                f"{v2_m['duration_ms']:.1f} | ${v1_m['estimated_cost_usd']:.6f} | "
                f"${v2_m['estimated_cost_usd']:.6f} | {pass_str} | "
                f"`{v1['trace_id'][:12]}...` | `{v2['trace_id'][:12]}...` |"
            )

    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run TracePatch CI v1 vs v2 benchmark comparisons across all 4 fixtures."
    )
    parser.add_argument(
        "--mode",
        choices=["auto", "deterministic", "live"],
        default="auto",
        help="Execution mode (default: auto).",
    )
    parser.add_argument(
        "--export-fallback",
        type=Path,
        default=None,
        help="Optional output path to export full JSON benchmark bundle.",
    )
    parser.add_argument(
        "--markdown-report",
        type=Path,
        default=None,
        help="Optional output path to write Markdown A/B benchmark summary.",
    )
    args = parser.parse_args(argv)

    bundle = run_benchmark_suite(args.mode)

    if args.export_fallback is not None:
        args.export_fallback.parent.mkdir(parents=True, exist_ok=True)
        args.export_fallback.write_text(
            json.dumps(bundle, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"Exported JSON bundle -> {args.export_fallback}")

    report = render_markdown_report(bundle)
    if args.markdown_report is not None:
        args.markdown_report.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_report.write_text(report, encoding="utf-8")
        print(f"Exported Markdown report -> {args.markdown_report}")

    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
